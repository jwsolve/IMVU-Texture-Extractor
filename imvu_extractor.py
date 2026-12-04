import requests
import zipfile
import io
import os
import json
import re
from typing import List, Dict, Any, Optional, Union

class ProductExtractor:
    """Core IMVU product extraction functionality"""
    
    def __init__(self):
        self.base_url = "https://userimages-akm.imvu.com/productdata"
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Accept': 'application/json, text/plain, */*',
            'Accept-Language': 'en-US,en;q=0.9',
            'Accept-Encoding': 'gzip, deflate, br'
        })
        self.timeout = 30
    
    def extract_product_to_zip(self, product_id: Union[int, str]) -> Optional[bytes]:
        """
        Extract all product files and return as ZIP bytes
        
        Args:
            product_id: IMVU product ID
            
        Returns:
            ZIP file bytes or None if extraction fails
        """
        try:
            manifest = self._get_manifest(product_id)
            zip_buffer = io.BytesIO()
            
            with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
                for file_info in manifest['files']:
                    file_data = self._download_file(file_info, manifest)
                    if file_data:
                        filename = self._get_safe_filename(file_info['name'])
                        zip_file.writestr(filename, file_data)
            
            return zip_buffer.getvalue()
            
        except Exception as e:
            print(f"Error extracting product {product_id}: {str(e)}")
            return None
    
    def extract_to_folder(self, product_id: Union[int, str], output_folder: str) -> bool:
        """
        Extract product textures to a folder
        
        Args:
            product_id: IMVU product ID
            output_folder: Path to output folder
            
        Returns:
            True if successful, False otherwise
        """
        try:
            manifest = self._get_manifest(product_id)
            os.makedirs(output_folder, exist_ok=True)
            
            success_count = 0
            total_files = len(manifest['files'])
            
            print(f"Extracting {total_files} files for product {product_id}...")
            
            for idx, file_info in enumerate(manifest['files'], 1):
                file_data = self._download_file(file_info, manifest)
                if file_data:
                    filename = self._get_safe_filename(file_info['name'])
                    filepath = os.path.join(output_folder, filename)
                    
                    with open(filepath, 'wb') as f:
                        f.write(file_data)
                    
                    success_count += 1
                    print(f"  [{idx}/{total_files}] Downloaded: {filename}")
                else:
                    print(f"  [{idx}/{total_files}] Failed: {file_info.get('name', 'unknown')}")
            
            print(f"\nExtraction complete: {success_count}/{total_files} files downloaded")
            return success_count > 0
            
        except Exception as e:
            print(f"Error extracting to folder: {str(e)}")
            return False
    
    def get_product_info(self, product_id: Union[int, str]) -> Optional[Dict[str, Any]]:
        """
        Get product information without downloading files
        
        Args:
            product_id: IMVU product ID
            
        Returns:
            Product manifest or None if not found
        """
        try:
            return self._get_manifest(product_id)
        except Exception as e:
            print(f"Error getting product info: {str(e)}")
            return None
    
    def _get_manifest(self, product_id: Union[int, str]) -> Dict[str, Any]:
        """
        Find the latest revision and get _contents.json manifest
        
        Args:
            product_id: IMVU product ID
            
        Returns:
            Product manifest dictionary
            
        Raises:
            Exception: If manifest cannot be retrieved
        """
        pid = str(product_id)
        latest_revision = self._find_latest_revision(pid)
        
        if latest_revision == 0:
            raise Exception(f"No valid revisions found for product {pid}")
        
        contents_url = f"{self.base_url}/{pid}/{latest_revision}/_contents.json"
        
        try:
            response = self.session.get(contents_url, timeout=self.timeout)
            response.raise_for_status()
        except requests.RequestException as e:
            raise Exception(f"Could not download manifest: {str(e)}")
        
        try:
            files = response.json()
            if not isinstance(files, list):
                raise ValueError("Manifest data is not a list")
        except (json.JSONDecodeError, ValueError) as e:
            raise Exception(f"Invalid manifest data: {str(e)}")
        
        return {
            'id': int(pid),
            'revision': latest_revision,
            'files': files
        }
    
    def _find_latest_revision(self, product_id: str) -> int:
        """
        Find the highest valid revision number
        
        Args:
            product_id: IMVU product ID
            
        Returns:
            Latest revision number (0 if none found)
        """
        max_attempts = 15  # Increased from 10 for products with many revisions
        
        for i in range(1, max_attempts + 1):
            test_url = f"{self.base_url}/{product_id}/{i}/_contents.json"
            try:
                # Use HEAD request to check existence without downloading content
                response = self.session.head(test_url, timeout=5)
                if response.status_code != 200:
                    # No more revisions found
                    return i - 1
            except requests.RequestException:
                # Network error or timeout
                return i - 1
        
        # If we get here, we found revisions up to max_attempts
        return max_attempts
    
    def _download_file(self, file_info: Dict[str, Any], manifest: Dict[str, Any]) -> Optional[bytes]:
        """
        Download individual file
        
        Args:
            file_info: File information from manifest
            manifest: Product manifest
            
        Returns:
            File content as bytes or None if download fails
        """
        try:
            # Construct file URL
            file_url = file_info.get('url') or file_info['name']
            full_url = f"{self.base_url}/{manifest['id']}/{manifest['revision']}/{file_url}"
            
            response = self.session.get(full_url, timeout=self.timeout)
            
            if response.status_code == 200:
                return response.content
            else:
                print(f"  Download failed: {file_url} (HTTP {response.status_code})")
                return None
                
        except requests.RequestException as e:
            print(f"  Download error for {file_info.get('name', 'unknown')}: {str(e)}")
            return None
        except Exception as e:
            print(f"  Unexpected error: {str(e)}")
            return None
    
    def _get_safe_filename(self, filename: str) -> str:
        """
        Ensure filename is safe for file system
        
        Args:
            filename: Original filename
            
        Returns:
            Safe filename with problematic characters replaced
        """
        # Remove or replace problematic characters
        invalid_chars = '<>:"/\\|?*'
        for char in invalid_chars:
            filename = filename.replace(char, '_')
        
        # Remove multiple underscores and trim
        filename = re.sub(r'_+', '_', filename)
        filename = filename.strip('_. ')
        
        # Ensure filename is not empty
        if not filename:
            filename = "unnamed_file"
        
        return filename
    
    def batch_extract(self, product_ids: List[Union[int, str]], output_base: str = "downloads") -> Dict[str, Any]:
        """
        Extract multiple products in batch
        
        Args:
            product_ids: List of product IDs
            output_base: Base output directory
            
        Returns:
            Dictionary with extraction results
        """
        results = {
            'total': len(product_ids),
            'successful': 0,
            'failed': 0,
            'details': []
        }
        
        for product_id in product_ids:
            pid_str = str(product_id)
            output_folder = os.path.join(output_base, pid_str)
            
            try:
                success = self.extract_to_folder(product_id, output_folder)
                
                if success:
                    results['successful'] += 1
                    results['details'].append({
                        'product_id': pid_str,
                        'status': 'success',
                        'folder': output_folder
                    })
                else:
                    results['failed'] += 1
                    results['details'].append({
                        'product_id': pid_str,
                        'status': 'failed',
                        'error': 'Extraction failed'
                    })
                    
            except Exception as e:
                results['failed'] += 1
                results['details'].append({
                    'product_id': pid_str,
                    'status': 'error',
                    'error': str(e)
                })
        
        return results


# Utility function for quick extraction
def extract_imvu_product(product_id: Union[int, str], output_path: str = None) -> bool:
    """
    Quick function to extract IMVU product
    
    Args:
        product_id: IMVU product ID
        output_path: Output folder path (default: downloads/{product_id})
        
    Returns:
        True if successful, False otherwise
    """
    extractor = ProductExtractor()
    
    if output_path is None:
        output_path = os.path.join("downloads", str(product_id))
    
    try:
        return extractor.extract_to_folder(product_id, output_path)
    except Exception as e:
        print(f"Error: {str(e)}")
        return False


# Command-line interface
if __name__ == "__main__":
    import argparse
    
    parser = argparse.ArgumentParser(description="IMVU Product Extractor")
    parser.add_argument("product_id", help="IMVU Product ID")
    parser.add_argument("-o", "--output", help="Output directory", default=None)
    parser.add_argument("-z", "--zip", help="Create ZIP instead of folder", action="store_true")
    
    args = parser.parse_args()
    
    extractor = ProductExtractor()
    
    if args.zip:
        zip_data = extractor.extract_product_to_zip(args.product_id)
        if zip_data:
            zip_filename = f"imvu_product_{args.product_id}.zip"
            with open(zip_filename, 'wb') as f:
                f.write(zip_data)
            print(f"ZIP file created: {zip_filename}")
        else:
            print("Failed to create ZIP file")
    else:
        output_dir = args.output or os.path.join("downloads", args.product_id)
        success = extractor.extract_to_folder(args.product_id, output_dir)
        if success:
            print(f"Files extracted to: {output_dir}")
        else:
            print("Extraction failed")
