import os
import time
import threading

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)

import app as asset_studio

# Ensure all application paths resolve to the existing project directory.
asset_studio.app.config['DOWNLOAD_FOLDER'] = os.path.join(BASE_DIR, 'downloads')
asset_studio.app.config['CACHE_FOLDER'] = os.path.join(BASE_DIR, 'cache')

# Prepare existing directories and database.
os.makedirs(asset_studio.app.config['DOWNLOAD_FOLDER'], exist_ok=True)
os.makedirs(asset_studio.app.config['CACHE_FOLDER'], exist_ok=True)

asset_studio.init_db()

# Initialise the existing cache manager.
asset_studio.cache_manager = asset_studio.CacheManager(
    asset_studio.app.config['CACHE_FOLDER']
)

asset_studio.app.config['start_time'] = time.time()

# Start the application's existing cleanup routine.
cleanup_thread = threading.Thread(
    target=asset_studio.schedule_cleanup,
    name='asset-studio-cleanup',
    daemon=True
)
cleanup_thread.start()

# Gunicorn application entry point.
app = asset_studio.app
