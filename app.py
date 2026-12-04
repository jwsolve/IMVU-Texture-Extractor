from flask import Flask, render_template, request, jsonify, send_file, session, make_response
import os
import json
import time
import threading
import hashlib
import shutil
import zipfile
import io
import csv
import re
from typing import Dict, List, Optional, Tuple
from functools import wraps
from datetime import datetime, timedelta
from werkzeug.utils import secure_filename
from imvu_extractor import ProductExtractor
from PIL import Image
import requests
from io import BytesIO
import tempfile
import subprocess
import sys
import sqlite3

# --- DATABASE SETUP ---
DB_PATH = 'catalog.db'

def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    # ---- Migration: add missing columns ----
    c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='products'")
    if c.fetchone():
        c.execute("PRAGMA table_info(products)")
        columns = [row[1] for row in c.fetchall()]
        if 'last_extraction' not in columns:
            c.execute("ALTER TABLE products ADD COLUMN last_extraction TIMESTAMP")
            print("✅ Added column 'last_extraction' to products table.")

    c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='files'")
    if c.fetchone():
        c.execute("PRAGMA table_info(files)")
        columns = [row[1] for row in c.fetchall()]
        if 'revision' not in columns:
            c.execute("ALTER TABLE files ADD COLUMN revision INTEGER")
            print("✅ Added column 'revision' to files table.")

    # ---- Create tables with the correct schema ----
    c.execute('''
        CREATE TABLE IF NOT EXISTS products (
            product_id TEXT PRIMARY KEY,
            product_name TEXT,
            last_extraction TIMESTAMP
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS revisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id TEXT,
            revision INTEGER,
            extraction_date TIMESTAMP,
            file_count INTEGER,
            total_size INTEGER,
            manifest_json TEXT,
            FOREIGN KEY (product_id) REFERENCES products (product_id),
            UNIQUE(product_id, revision)
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id TEXT,
            revision INTEGER,
            filename TEXT,
            file_type TEXT,
            size INTEGER,
            path TEXT,
            FOREIGN KEY (product_id, revision) REFERENCES revisions (product_id, revision)
        )
    ''')
    conn.commit()
    conn.close()

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def determine_file_type(filename: str) -> str:
    ext = os.path.splitext(filename)[1].lower()
    if ext in ('.xmf', '.cm3', '.obj', '.fbx', '.dae', '.blend', '.3ds', '.stl'):
        return 'mesh'
    elif ext in ('.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.tiff', '.svg'):
        return 'texture'
    elif ext == '.xsf':
        return 'skeleton'
    elif ext == '.xrf':
        return 'material'
    else:
        return 'other'

def save_revision_to_db(product_id, revision, product_name, files_data, total_size, manifest):
    conn = get_db()
    c = conn.cursor()
    # Use an ISO-formatted timestamp for SQLite.
    # This avoids the deprecated automatic datetime adapter in Python 3.12+.
    now = datetime.now().isoformat()

    # Update product
    c.execute('''
        INSERT OR REPLACE INTO products (product_id, product_name, last_extraction)
        VALUES (?, ?, ?)
    ''', (product_id, product_name, now))

    # Insert revision
    c.execute('''
        INSERT OR REPLACE INTO revisions (product_id, revision, extraction_date, file_count, total_size, manifest_json)
        VALUES (?, ?, ?, ?, ?, ?)
    ''', (product_id, revision, now, len(files_data), total_size, json.dumps(manifest)))
    # Delete old files for this revision (in case of re-extraction)
    c.execute('DELETE FROM files WHERE product_id = ? AND revision = ?', (product_id, revision))
    for f in files_data:
        file_type = determine_file_type(f['name'])
        c.execute('''
            INSERT INTO files (product_id, revision, filename, file_type, size, path)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (product_id, revision, f['name'], file_type, f['size'], f['name']))
    conn.commit()
    conn.close()

# --- FLASK APP ---
app = Flask(__name__)
app.secret_key = os.urandom(24)
app.config['DOWNLOAD_FOLDER'] = 'downloads'
app.config['CACHE_FOLDER'] = 'cache'
app.config['MAX_CONTENT_LENGTH'] = 500 * 1024 * 1024  # 500 MB
app.config['CLEANUP_INTERVAL'] = 3600
app.config['CACHE_DURATION'] = 3600

# Store extraction sessions
extraction_sessions: Dict[str, Dict] = {}
# Store download progress
download_progress: Dict[str, Dict] = {}
# Rate limiting storage
rate_limits: Dict[str, List[datetime]] = {}
# User preferences storage
user_preferences: Dict[str, Dict] = {}
cache_manager = None

# ==================== HELPER FUNCTIONS ====================

def is_image_file(filename: str) -> bool:
    image_extensions = {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.tiff', '.svg'}
    return any(filename.lower().endswith(ext) for ext in image_extensions)

def is_model_file(filename: str) -> bool:
    model_extensions = {'.obj', '.fbx', '.dae', '.blend', '.3ds', '.stl', '.xmf', '.xsf', '.cm3'}
    return any(filename.lower().endswith(ext) for ext in model_extensions)

def get_file_size(filepath: str) -> int:
    try:
        return os.path.getsize(filepath)
    except:
        return 0

def format_file_size(size_bytes: int) -> str:
    if size_bytes == 0:
        return "0 B"
    for unit in ['B', 'KB', 'MB', 'GB']:
        if size_bytes < 1024.0:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024.0
    return f"{size_bytes:.1f} TB"

def format_time(seconds: int) -> str:
    if seconds < 0:
        return "calculating..."
    if seconds < 60:
        return f"{seconds}s"
    elif seconds < 3600:
        minutes = seconds // 60
        remaining_seconds = seconds % 60
        return f"{minutes}m {remaining_seconds}s"
    else:
        hours = seconds // 3600
        remaining_minutes = (seconds % 3600) // 60
        return f"{hours}h {remaining_minutes}m"

# ==================== RATE LIMITING ====================

def rate_limit(limit: int = 10, window: int = 60):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            client_id = request.remote_addr
            if request.headers.get('X-Forwarded-For'):
                client_id = request.headers.get('X-Forwarded-For')
            now = datetime.now()
            if client_id in rate_limits:
                rate_limits[client_id] = [
                    t for t in rate_limits[client_id]
                    if now - t < timedelta(seconds=window)
                ]
            else:
                rate_limits[client_id] = []
            if len(rate_limits[client_id]) >= limit:
                return jsonify({
                    'error': f'Rate limit exceeded. Maximum {limit} requests per {window} seconds.',
                    'retry_after': window
                }), 429
            rate_limits[client_id].append(now)
            return f(*args, **kwargs)
        return decorated_function
    return decorator

# ==================== CACHE MANAGER ====================

class CacheManager:
    def __init__(self, cache_dir: str = 'cache'):
        self.cache_dir = cache_dir
        self.metadata_file = os.path.join(cache_dir, 'metadata.json')
        os.makedirs(cache_dir, exist_ok=True)
        self.load_metadata()

    def load_metadata(self):
        if os.path.exists(self.metadata_file):
            try:
                with open(self.metadata_file, 'r') as f:
                    self.metadata = json.load(f)
            except:
                self.metadata = {}
        else:
            self.metadata = {}

    def save_metadata(self):
        with open(self.metadata_file, 'w') as f:
            json.dump(self.metadata, f)

    def get_cached_manifest(self, product_id: str) -> Optional[Dict]:
        if product_id in self.metadata:
            cache_info = self.metadata[product_id]
            cache_time = cache_info.get('timestamp', 0)
            if time.time() - cache_time < app.config['CACHE_DURATION']:
                cache_file = os.path.join(self.cache_dir, f'{product_id}_manifest.json')
                if os.path.exists(cache_file):
                    try:
                        with open(cache_file, 'r') as f:
                            return json.load(f)
                    except:
                        pass
        return None

    def cache_manifest(self, product_id: str, manifest: Dict):
        cache_file = os.path.join(self.cache_dir, f'{product_id}_manifest.json')
        with open(cache_file, 'w') as f:
            json.dump(manifest, f)
        self.metadata[product_id] = {
            'timestamp': time.time(),
            'type': 'manifest',
            'file_count': len(manifest.get('files', []))
        }
        self.save_metadata()

    def cleanup_expired(self):
        current_time = time.time()
        expired = []
        for product_id, info in self.metadata.items():
            if current_time - info.get('timestamp', 0) > app.config['CACHE_DURATION']:
                expired.append(product_id)
                manifest_file = os.path.join(self.cache_dir, f'{product_id}_manifest.json')
                if os.path.exists(manifest_file):
                    os.remove(manifest_file)
        for product_id in expired:
            del self.metadata[product_id]
        self.save_metadata()

# ==================== SESSION CLEANUP ====================

def cleanup_old_sessions():
    current_time = time.time()
    expired_sessions = []
    for session_id, session_data in extraction_sessions.items():
        created_at = session_data.get('created_at', 0)
        if current_time - created_at > 3600:
            expired_sessions.append(session_id)
    for session_id in expired_sessions:
        del extraction_sessions[session_id]

def schedule_cleanup():
    while True:
        time.sleep(app.config['CLEANUP_INTERVAL'])
        cleanup_old_sessions()
        if cache_manager:
            cache_manager.cleanup_expired()

# ==================== WEB PRODUCT EXTRACTOR ====================

class WebProductExtractor(ProductExtractor):
    def get_manifest_only(self, product_id: str) -> Dict[str, any]:
        cached_manifest = cache_manager.get_cached_manifest(product_id)
        if cached_manifest:
            return cached_manifest
        manifest = self._get_manifest(product_id)
        cache_manager.cache_manifest(product_id, manifest)
        return manifest

    def get_manifest_for_revision(self, product_id: str, revision: int) -> Dict[str, any]:
        """Fetch manifest for a specific revision."""
        pid = str(product_id)
        contents_url = f"{self.base_url}/{pid}/{revision}/_contents.json"
        try:
            response = self.session.get(contents_url, timeout=self.timeout)
            response.raise_for_status()
            files = response.json()
            if not isinstance(files, list):
                raise ValueError("Manifest data is not a list")
            return {
                'id': int(pid),
                'revision': revision,
                'files': files
            }
        except Exception as e:
            raise Exception(f"Could not fetch manifest for revision {revision}: {str(e)}")

    def _get_file_url(self, file_info: Dict, manifest: Dict) -> Optional[str]:
        product_id = manifest.get('id')
        revision = manifest.get('revision')
        url = file_info.get('url')
        if url:
            if url.startswith('http'):
                return url
            return f"{self.base_url}/{product_id}/{revision}/{url}"
        filename = file_info.get('name')
        if filename:
            if filename.lower().endswith(('.jpg', '.jpeg', '.png', '.gif', '.webp')):
                return f"{self.base_url}/{product_id}/{revision}/textures/{filename}"
            return f"{self.base_url}/{product_id}/{revision}/{filename}"
        return None

    def _get_alternative_urls(self, file_info: Dict, manifest: Dict) -> List[str]:
        product_id = manifest.get('id')
        revision = manifest.get('revision')
        filename = file_info.get('name', '')
        alt_urls = []
        if filename:
            base = f"{self.base_url}/{product_id}/{revision}"
            if filename.lower().endswith(('.jpg', '.jpeg', '.png', '.gif', '.webp')):
                alt_urls.append(f"{base}/textures/{filename}")
                alt_urls.append(f"{base}/images/{filename}")
                alt_urls.append(f"{base}/assets/{filename}")
            alt_urls.append(f"{base}/files/{filename}")
            alt_urls.append(f"{base}/{filename}")
        return alt_urls

    def _download_file_with_callback(self, file_info: Dict, manifest: Dict,
                                     progress_callback) -> Optional[bytes]:
        try:
            file_url = self._get_file_url(file_info, manifest)
            if not file_url:
                return None
            response = self.session.get(file_url, stream=True, timeout=30)
            if response.status_code == 404:
                for alt_url in self._get_alternative_urls(file_info, manifest):
                    response = self.session.get(alt_url, stream=True, timeout=30)
                    if response.status_code == 200:
                        file_url = alt_url
                        break
                if response.status_code != 200:
                    return None
            response.raise_for_status()
            total_size = int(response.headers.get('content-length', file_info.get('size', 0)))
            content = bytearray()
            downloaded = 0
            for chunk in response.iter_content(chunk_size=8192):
                if chunk:
                    content.extend(chunk)
                    downloaded += len(chunk)
                    if progress_callback:
                        progress_callback(downloaded, total_size)
            return bytes(content)
        except Exception as e:
            print(f"Download error: {e}")
            return None

    def download_selected_files(self, product_id: str, selected_files: List[str],
                                manifest: Dict[str, any], session_id: str = None) -> str:
        product_folder = os.path.join(app.config['DOWNLOAD_FOLDER'], product_id)
        os.makedirs(product_folder, exist_ok=True)
        downloaded_files = []
        failed_files = []
        total_files = len(selected_files)
        total_size = 0
        files_to_download = []
        for filename in selected_files:
            file_info = None
            for f in manifest['files']:
                if self._get_safe_filename(f['name']) == filename:
                    file_info = f
                    break
            if file_info:
                file_size = file_info.get('size', 0)
                total_size += file_size
                files_to_download.append({
                    'filename': filename,
                    'file_info': file_info,
                    'size': file_size
                })
        if session_id and session_id in download_progress:
            download_progress[session_id].update({
                'total_size': total_size,
                'downloaded_size': 0,
                'start_time': time.time(),
                'speed': 0,
                'eta': 0,
                'total_files': total_files,
                'completed_files': 0
            })
        downloaded_size = 0
        start_time = time.time()
        for idx, file_data in enumerate(files_to_download):
            filename = file_data['filename']
            file_info = file_data['file_info']
            file_size = file_data['size']
            if session_id and session_id in download_progress:
                download_progress[session_id].update({
                    'current_file': filename,
                    'current_file_size': file_size,
                    'current_file_progress': 0,
                    'completed_files': idx,
                    'total_files': total_files,
                    'status': 'downloading'
                })
            try:
                file_data_bytes = self._download_file_with_callback(
                    file_info, manifest,
                    lambda downloaded, total: self._update_file_progress(
                        session_id, filename, downloaded, total,
                        downloaded_size, total_size, start_time
                    )
                )
                if file_data_bytes:
                    filepath = os.path.join(product_folder, filename)
                    with open(filepath, 'wb') as f:
                        f.write(file_data_bytes)
                    downloaded_files.append(filename)
                    downloaded_size += file_size
                    if session_id and session_id in download_progress:
                        overall_progress = (downloaded_size / total_size) * 100 if total_size > 0 else 0
                        elapsed = time.time() - start_time
                        speed = downloaded_size / elapsed if elapsed > 0 else 0
                        eta = (total_size - downloaded_size) / speed if speed > 0 else 0
                        download_progress[session_id].update({
                            'downloaded_size': downloaded_size,
                            'progress': overall_progress,
                            'speed': speed,
                            'eta': eta,
                            'completed_files': idx + 1
                        })
                else:
                    failed_files.append(filename)
            except Exception as e:
                failed_files.append(filename)
                print(f"Error downloading {filename}: {e}")
        if session_id and session_id in download_progress:
            download_progress[session_id].update({
                'status': 'complete' if not failed_files else 'partial',
                'progress': 100,
                'completed_files': len(downloaded_files),
                'total_files': total_files,
                'current_file': None,
                'failed_files': failed_files,
                'downloaded_files': downloaded_files,
                'total_time': time.time() - start_time
            })
        return product_folder

    def _update_file_progress(self, session_id, filename, downloaded, total,
                               total_downloaded, grand_total, start_time):
        if session_id and session_id in download_progress:
            file_progress = (downloaded / total) * 100 if total > 0 else 0
            current_total_downloaded = total_downloaded + downloaded
            overall_progress = (current_total_downloaded / grand_total) * 100 if grand_total > 0 else 0
            elapsed = time.time() - start_time
            speed = current_total_downloaded / elapsed if elapsed > 0 else 0
            eta = (grand_total - current_total_downloaded) / speed if speed > 0 else 0
            download_progress[session_id].update({
                'current_file_progress': file_progress,
                'progress': overall_progress,
                'downloaded_size': current_total_downloaded,
                'speed': speed,
                'eta': eta,
                'last_update': time.time()
            })

# ==================== BACKGROUND EXTRACTION ====================

def background_extraction(product_id: str, session_id: str):
    try:
        extraction_sessions[session_id].update({
            'status': 'fetching_manifest',
            'progress': 25,
            'message': 'Fetching product manifest...'
        })
        extractor = WebProductExtractor()
        manifest = extractor.get_manifest_only(product_id)
        revision = manifest.get('revision', 0)

        extraction_sessions[session_id].update({
            'status': 'processing_files',
            'progress': 50,
            'message': 'Processing file list...'
        })
        product_title = manifest.get('product_name') or manifest.get('title') or f"Product {product_id}"
        files_data = []
        total_size = 0
        for file_info in manifest['files']:
            safe_filename = extractor._get_safe_filename(file_info['name'])
            file_size = file_info.get('size', 0)
            total_size += file_size
            files_data.append({
                'name': safe_filename,
                'original_name': file_info['name'],
                'url': file_info.get('url', ''),
                'tags': file_info.get('tags', []),
                'dimensions': file_info.get('original_dimensions', ''),
                'is_image': is_image_file(safe_filename),
                'is_model': is_model_file(safe_filename),
                'size': file_size,
                'size_formatted': format_file_size(file_size)
            })
        files_data.sort(key=lambda x: (not x['is_image'], not x['is_model'], x['name']))

        # Save to catalog database with revision info
        image_count = sum(1 for f in files_data if f['is_image'])
        model_count = sum(1 for f in files_data if f['is_model'])
        save_revision_to_db(
            product_id=product_id,
            revision=revision,
            product_name=product_title,
            files_data=files_data,
            total_size=total_size,
            manifest=manifest
        )

        extraction_sessions[session_id].update({
            'status': 'success',
            'progress': 100,
            'manifest': manifest,
            'product_title': product_title,
            'revision': revision,
            'files': files_data,
            'total_size': format_file_size(total_size),
            'total_size_bytes': total_size,
            'file_count': len(files_data),
            'image_count': image_count,
            'model_count': model_count
        })
    except Exception as e:
        extraction_sessions[session_id].update({
            'status': 'error',
            'error': str(e),
            'message': f'Extraction failed: {str(e)}'
        })

# ==================== ROUTES ====================

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/search', methods=['POST'])
@rate_limit(limit=20, window=60)
def search_product():
    product_id = request.json.get('product_id', '').strip()
    if not product_id or not product_id.isdigit():
        return jsonify({'error': 'Valid numeric Product ID is required'}), 400
    session_id = f"session_{product_id}_{int(time.time())}"
    extraction_sessions[session_id] = {
        'status': 'processing',
        'created_at': time.time(),
        'product_id': product_id,
        'progress': 0,
        'message': 'Starting extraction...'
    }
    thread = threading.Thread(target=background_extraction, args=(product_id, session_id))
    thread.daemon = True
    thread.start()
    return jsonify({'session_id': session_id})

@app.route('/status/<session_id>')
def get_status(session_id):
    session_data = extraction_sessions.get(session_id, {})
    response_data = {**session_data, 'timestamp': time.time()}
    if 'manifest' in response_data:
        del response_data['manifest']
    return jsonify(response_data)

@app.route('/files/<session_id>')
def get_files(session_id):
    session_data = extraction_sessions.get(session_id, {})
    if session_data.get('status') != 'success':
        return jsonify({'error': 'Files not ready yet'}), 400
    files = session_data.get('files', []).copy()
    file_type = request.args.get('type', 'all')
    sort_by = request.args.get('sort', 'name')
    search = request.args.get('search', '').lower()
    if file_type == 'image':
        files = [f for f in files if f.get('is_image')]
    elif file_type == 'model':
        files = [f for f in files if f.get('is_model')]
    if search:
        files = [f for f in files if search in f['name'].lower()]
    if sort_by == 'name':
        files.sort(key=lambda x: x['name'])
    elif sort_by == 'size':
        files.sort(key=lambda x: x.get('size', 0), reverse=True)
    return jsonify({
        'files': files,
        'total': len(files),
        'total_size': session_data.get('total_size', '0 B'),
        'total_size_bytes': session_data.get('total_size_bytes', 0)
    })

@app.route('/download', methods=['POST'])
@rate_limit(limit=10, window=60)
def download_files():
    data = request.json
    product_id = data.get('product_id')
    selected_files = data.get('selected_files', [])
    session_id = data.get('session_id')
    if not product_id or not selected_files:
        return jsonify({'error': 'Product ID and file selection required'}), 400
    download_session_id = f"download_{int(time.time() * 1000)}"
    session_data = extraction_sessions.get(session_id, {})
    files_data = session_data.get('files', [])
    total_size = 0
    for file in files_data:
        if file['name'] in selected_files:
            total_size += file.get('size', 0)
    download_progress[download_session_id] = {
        'status': 'starting',
        'progress': 0,
        'completed_files': 0,
        'total_files': len(selected_files),
        'current_file': None,
        'product_id': product_id,
        'started_at': time.time(),
        'total_size': total_size,
        'downloaded_size': 0,
        'speed': 0,
        'eta': 0,
        'selected_files_list': selected_files
    }
    try:
        extractor = WebProductExtractor()
        if 'manifest' not in session_data:
            return jsonify({'error': 'Session expired, please search again'}), 400
        def background_download():
            try:
                extractor.download_selected_files(product_id, selected_files, session_data['manifest'], download_session_id)
            except Exception as e:
                download_progress[download_session_id].update({
                    'status': 'error',
                    'error': str(e)
                })
        thread = threading.Thread(target=background_download)
        thread.daemon = True
        thread.start()
        return jsonify({
            'success': True,
            'download_session_id': download_session_id,
            'message': f'Download started for {len(selected_files)} files',
            'total_size': format_file_size(total_size),
            'total_files': len(selected_files)
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/download-progress/<download_session_id>')
def get_download_progress(download_session_id):
    progress = download_progress.get(download_session_id, {})
    if 'speed' in progress:
        progress['speed_formatted'] = format_file_size(progress['speed']) + '/s'
    if 'eta' in progress:
        progress['eta_formatted'] = format_time(int(progress['eta']))
    return jsonify(progress)

@app.route('/download-file/<product_id>/<path:filename>')
def download_single_file(product_id, filename):
    filename = os.path.basename(filename)
    file_path = os.path.join(app.config['DOWNLOAD_FOLDER'], product_id, filename)
    if not os.path.exists(file_path):
        possible = [
            file_path,
            os.path.join(app.config['DOWNLOAD_FOLDER'], product_id, 'textures', filename),
            os.path.join(app.config['DOWNLOAD_FOLDER'], product_id, 'images', filename),
        ]
        for p in possible:
            if os.path.exists(p):
                file_path = p
                break
        else:
            return jsonify({'error': 'File not found'}), 404
    ext = os.path.splitext(filename)[1].lower()
    mime_types = {
        '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png',
        '.gif': 'image/gif', '.webp': 'image/webp', '.svg': 'image/svg+xml',
        '.bmp': 'image/bmp', '.tiff': 'image/tiff', '.obj': 'model/obj',
        '.fbx': 'model/fbx', '.dae': 'model/dae', '.stl': 'model/stl',
        '.xmf': 'model/xmf', '.xsf': 'model/xsf',
        '.txt': 'text/plain', '.json': 'application/json'
    }
    mimetype = mime_types.get(ext, 'application/octet-stream')
    return send_file(file_path, as_attachment=True, download_name=filename, mimetype=mimetype)

@app.route('/download-zip', methods=['POST'])
def download_zip():
    data = request.json
    product_id = data.get('product_id')
    revision = data.get('revision')  # optional, if not specified use latest downloaded files
    if not product_id:
        return jsonify({'error': 'Product ID required'}), 400

    product_folder = os.path.join(app.config['DOWNLOAD_FOLDER'], product_id)
    if not os.path.exists(product_folder):
        return jsonify({'error': 'Product folder not found'}), 404

    # If revision is specified, we could filter files by revision,
    # but since the download folder contains the latest extracted files,
    # we just zip everything. For revision-specific ZIP, we'd need to
    # fetch files from DB and download from manifest again.
    # For simplicity, we'll zip whatever is on disk.
    zip_buffer = io.BytesIO()
    file_count = 0
    with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
        for root, dirs, files in os.walk(product_folder):
            for file in files:
                if not file.endswith('.zip'):
                    file_path = os.path.join(root, file)
                    arcname = os.path.relpath(file_path, product_folder)
                    zip_file.write(file_path, arcname)
                    file_count += 1
        if file_count == 0:
            return jsonify({'error': 'No files available to zip'}), 404
    zip_buffer.seek(0)
    filename = f'{product_id}_files.zip'
    if revision:
        filename = f'{product_id}_rev{revision}.zip'
    return send_file(zip_buffer, mimetype='application/zip', as_attachment=True, download_name=filename)

# ==================== CATALOG & REVISION ROUTES ====================

@app.route('/api/catalog/products')
def api_catalog_products():
    conn = get_db()
    c = conn.cursor()
    search = request.args.get('search', '').strip()
    limit = request.args.get('limit', 50, type=int)
    offset = request.args.get('offset', 0, type=int)
    query = '''
        SELECT * FROM products
        WHERE product_name LIKE ? OR product_id LIKE ?
        ORDER BY last_extraction DESC
        LIMIT ? OFFSET ?
    '''
    search_param = f'%{search}%'
    rows = c.execute(query, (search_param, search_param, limit, offset)).fetchall()
    total = c.execute('SELECT COUNT(*) FROM products WHERE product_name LIKE ? OR product_id LIKE ?', (search_param, search_param)).fetchone()[0]
    conn.close()
    return jsonify({
        'products': [dict(row) for row in rows],
        'total': total,
        'limit': limit,
        'offset': offset
    })

@app.route('/api/catalog/stats')
def api_catalog_stats():
    conn = get_db()
    c = conn.cursor()
    total_products = c.execute('SELECT COUNT(*) FROM products').fetchone()[0] or 0
    total_revisions = c.execute('SELECT COUNT(*) FROM revisions').fetchone()[0] or 0
    total_files = c.execute('SELECT SUM(file_count) FROM revisions').fetchone()[0] or 0
    total_size = c.execute('SELECT SUM(total_size) FROM revisions').fetchone()[0] or 0
    conn.close()
    return jsonify({
        'total_products': total_products,
        'total_revisions': total_revisions,
        'total_files': total_files,
        'total_size': total_size
    })

@app.route('/api/product/<product_id>/revisions')
def api_revisions(product_id):
    conn = get_db()
    c = conn.cursor()
    rows = c.execute('''
        SELECT revision, extraction_date, file_count, total_size
        FROM revisions
        WHERE product_id = ?
        ORDER BY revision DESC
    ''', (product_id,)).fetchall()
    conn.close()
    return jsonify({'revisions': [dict(row) for row in rows]})

@app.route('/api/product/<product_id>/revision/<int:revision>/files')
def api_revision_files(product_id, revision):
    conn = get_db()
    c = conn.cursor()
    rows = c.execute('''
        SELECT filename, file_type, size, path
        FROM files
        WHERE product_id = ? AND revision = ?
        ORDER BY filename
    ''', (product_id, revision)).fetchall()
    conn.close()
    return jsonify({'files': [dict(row) for row in rows]})

@app.route('/api/product/<product_id>/diff/<int:rev1>/<int:rev2>')
def api_diff(product_id, rev1, rev2):
    conn = get_db()
    c = conn.cursor()
    files1 = set(row[0] for row in c.execute('SELECT filename FROM files WHERE product_id = ? AND revision = ?', (product_id, rev1)))
    files2 = set(row[0] for row in c.execute('SELECT filename FROM files WHERE product_id = ? AND revision = ?', (product_id, rev2)))
    conn.close()
    added = sorted(files2 - files1)
    removed = sorted(files1 - files2)
    common = sorted(files1 & files2)
    return jsonify({
        'added': added,
        'removed': removed,
        'common': common,
        'rev1': rev1,
        'rev2': rev2,
        'added_count': len(added),
        'removed_count': len(removed),
        'common_count': len(common)
    })

@app.route('/api/product/<product_id>/revision/<int:revision>/manifest')
def api_revision_manifest(product_id, revision):
    try:
        extractor = WebProductExtractor()
        manifest = extractor.get_manifest_for_revision(product_id, revision)
        return jsonify(manifest)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

# ==================== CONVERTER ROUTES ====================

@app.route('/convert', methods=['POST'])
def convert_xmf_to_fbx():
    if 'file' not in request.files:
        return jsonify({'error': 'No file part'}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'No selected file'}), 400
    if not file.filename.lower().endswith('.xmf'):
        return jsonify({'error': 'File must be .xmf'}), 400

    with tempfile.NamedTemporaryFile(delete=False, suffix='.xmf') as tmp_in:
        file.save(tmp_in.name)
        input_path = tmp_in.name
    with tempfile.NamedTemporaryFile(delete=False, suffix='.fbx') as tmp_out:
        output_path = tmp_out.name

    try:
        result = subprocess.run(
            [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'converter_worker.py'), input_path, output_path],
            capture_output=True,
            timeout=120
        )
        if result.returncode != 0:
            error_msg = result.stderr.decode() or result.stdout.decode() or 'Unknown error'
            return jsonify({'error': f'Conversion failed: {error_msg}'}), 500
        # Read the generated FBX into memory before cleanup. Flask may not
        # consume send_file() until after this function returns, so deleting
        # the temporary file in finally would otherwise cause a 500 response.
        with open(output_path, 'rb') as f:
            fbx_data = f.read()
        return send_file(
            BytesIO(fbx_data),
            as_attachment=True,
            download_name=file.filename.rsplit('.', 1)[0] + '.fbx',
            mimetype='model/fbx'
        )
    except subprocess.TimeoutExpired:
        return jsonify({'error': 'Conversion timed out'}), 500
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    finally:
        try:
            os.unlink(input_path)
            if os.path.exists(output_path):
                os.unlink(output_path)
        except:
            pass

@app.route('/convert-file/<product_id>/<path:filename>')
def convert_downloaded_file(product_id, filename):
    if not filename.lower().endswith('.xmf'):
        return jsonify({'error': 'File must be .xmf'}), 400
    filepath = os.path.join(app.config['DOWNLOAD_FOLDER'], product_id, filename)
    if not os.path.exists(filepath):
        return jsonify({'error': 'File not found'}), 404
    with tempfile.NamedTemporaryFile(delete=False, suffix='.fbx') as tmp_out:
        output_path = tmp_out.name
    try:
        result = subprocess.run(
            [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'converter_worker.py'), filepath, output_path],
            capture_output=True,
            timeout=120
        )
        if result.returncode != 0:
            error_msg = result.stderr.decode() or result.stdout.decode() or 'Unknown error'
            return jsonify({'error': f'Conversion failed: {error_msg}'}), 500
        # Read the generated FBX into memory before cleanup. Flask may not
        # consume send_file() until after this function returns, so deleting
        # the temporary file in finally would otherwise cause a 500 response.
        with open(output_path, 'rb') as f:
            fbx_data = f.read()
        return send_file(
            BytesIO(fbx_data),
            as_attachment=True,
            download_name=filename.rsplit('.', 1)[0] + '.fbx',
            mimetype='model/fbx'
        )
    except subprocess.TimeoutExpired:
        return jsonify({'error': 'Conversion timed out'}), 500
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    finally:
        try:
            if os.path.exists(output_path):
                os.unlink(output_path)
        except:
            pass

# ==================== PREFERENCES ====================

@app.route('/set-preferences', methods=['POST'])
def set_preferences():
    prefs = request.json
    user_id = request.cookies.get('user_id')
    if not user_id:
        user_id = hashlib.md5(str(time.time()).encode()).hexdigest()[:16]
        response = make_response(jsonify({'success': True, 'user_id': user_id}))
        response.set_cookie('user_id', user_id, max_age=31536000)
    else:
        response = jsonify({'success': True})
    if user_id not in user_preferences:
        user_preferences[user_id] = {}
    user_preferences[user_id].update(prefs)
    return response

@app.route('/preferences', methods=['GET'])
def get_preferences():
    user_id = request.cookies.get('user_id')
    if user_id and user_id in user_preferences:
        return jsonify(user_preferences[user_id])
    return jsonify({
        'auto_create_zip': False,
        'max_concurrent_downloads': 3,
        'sort_files_by': 'name'
    })

# ==================== ERROR HANDLERS ====================

@app.errorhandler(404)
def not_found(error):
    return jsonify({'error': 'Resource not found'}), 404

@app.errorhandler(500)
def internal_error(error):
    return jsonify({'error': 'Internal server error'}), 500

# ==================== INITIALIZATION ====================

if __name__ == '__main__':
    os.makedirs(app.config['DOWNLOAD_FOLDER'], exist_ok=True)
    os.makedirs(app.config['CACHE_FOLDER'], exist_ok=True)
    init_db()
    cache_manager = CacheManager(app.config['CACHE_FOLDER'])
    app.config['start_time'] = time.time()
    cleanup_thread = threading.Thread(target=schedule_cleanup, daemon=True)
    cleanup_thread.start()
    app.run(debug=True, port=5200, threaded=True)
