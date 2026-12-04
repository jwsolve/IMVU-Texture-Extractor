// script.js - Complete Dark Theme with IMVU Image Previews and Download Progress
let currentSessionId = null;
let currentFiles = [];
let currentView = 'list';
let currentDownloadSessionId = null;
let progressInterval = null;
const IMVU_IMAGE_BASE_URL = "https://userimages-akm.imvu.com/productdata";

// DOM elements cache
let domElements = {};

// Initialize DOM elements on load
function initDOMElements() {
    const ids = [
        'productId', 'loading', 'error', 'results', 'success',
        'error-message', 'success-message', 'productIdDisplay',
        'productTitle', 'fileList', 'fileGrid', 'selectedCount',
        'downloadBtn', 'modalTitle', 'modalImage', 'imageModal',
        'downloadProgressSection', 'downloadProgressBar', 'downloadProgressText',
        'downloadStatus', 'currentFileStatus'
    ];
    
    ids.forEach(id => {
        domElements[id] = document.getElementById(id);
    });
    
    console.log('DOM Elements initialized:', Object.keys(domElements).filter(key => domElements[key]));
}

function getElement(id) {
    const element = domElements[id];
    if (!element) {
        console.warn(`Element '${id}' not found in DOM cache`);
    }
    return element;
}

function safeTextContent(id, text) {
    const element = getElement(id);
    if (element) {
        element.textContent = text;
    }
}

function toggleVisibility(id, show) {
    const element = getElement(id);
    if (element) {
        if (show) {
            element.classList.remove('hidden');
        } else {
            element.classList.add('hidden');
        }
    }
}

function searchProduct() {
    const productIdInput = getElement('productId');
    if (!productIdInput) {
        console.error('Product ID input not found');
        return;
    }
    
    const productId = productIdInput.value.trim();
    
    if (!productId) {
        showError('Please enter a product ID');
        return;
    }
    
    // Show loading state
    toggleVisibility('loading', true);
    toggleVisibility('error', false);
    toggleVisibility('results', false);
    toggleVisibility('success', false);
    hideProgress();
    
    // Make API request
    fetch('/search', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify({ product_id: productId })
    })
    .then(response => response.json())
    .then(data => {
        if (data.error) {
            throw new Error(data.error);
        }
        
        currentSessionId = data.session_id;
        checkStatus();
    })
    .catch(error => {
        showError(error.message);
        toggleVisibility('loading', false);
    });
}

function checkStatus() {
    if (!currentSessionId) return;
    
    fetch(`/status/${currentSessionId}`)
        .then(response => response.json())
        .then(data => {
            console.log('Status response:', data);
            if (data.status === 'processing') {
                // Check again in 1 second
                setTimeout(checkStatus, 1000);
            } else if (data.status === 'success') {
                toggleVisibility('loading', false);
                displayResults(data);
            } else if (data.status === 'error') {
                throw new Error(data.error);
            }
        })
        .catch(error => {
            showError(error.message);
            toggleVisibility('loading', false);
        });
}

function displayResults(data) {
    currentFiles = data.files || [];
    const productIdInput = getElement('productId');
    if (!productIdInput) return;
    
    const productId = productIdInput.value;
    
    console.log('Raw files data:', currentFiles);
    
    // Construct full URLs for image files
    currentFiles.forEach(file => {
        if (isImageFile(file.name)) {
            // Store both local and CDN URLs
            file.localUrl = `/direct-image/${productId}/${encodeURIComponent(file.name)}`;
            file.cdnUrl = `${IMVU_IMAGE_BASE_URL}/${productId}/${encodeURIComponent(file.name)}`;
            file.url = file.cdnUrl; // Default to CDN for better performance
        } else if (file.url && !file.url.startsWith('http')) {
            file.url = getFullUrl(file.url);
        }
    });
    
    // Display product info
    safeTextContent('productIdDisplay', productId);
    
    // Display product title (fallback to product ID if not available)
    const productTitle = data.product_title || `Product ${productId}`;
    safeTextContent('productTitle', productTitle);
    
    // Update file lists
    updateFileList();
    updateFileGrid();
    
    toggleVisibility('results', true);
    updateSelectedCount();
}

function getFullUrl(url) {
    if (url.startsWith('http')) {
        return url;
    }
    
    if (url.startsWith('/')) {
        return window.location.origin + url;
    }
    
    const basePath = window.location.pathname.split('/').slice(0, -1).join('/');
    return window.location.origin + basePath + '/' + url;
}

function getImageUrl(file, productId) {
    // Try multiple URL sources for better reliability
    if (file.localUrl) return file.localUrl;
    if (file.cdnUrl) return file.cdnUrl;
    if (file.url && file.url.startsWith('http')) return file.url;
    
    if (isImageFile(file.name)) {
        return `/direct-image/${productId}/${encodeURIComponent(file.name)}`;
    }
    
    return null;
}

function updateFileList() {
    const fileList = getElement('fileList');
    if (!fileList) return;
    
    fileList.innerHTML = '';
    const productIdInput = getElement('productId');
    if (!productIdInput) return;
    
    const productId = productIdInput.value;
    
    currentFiles.forEach((file, index) => {
        const fileItem = document.createElement('div');
        fileItem.className = 'file-item';
        
        const isImage = isImageFile(file.name);
        const imageUrl = getImageUrl(file, productId);
        
        let previewContent;
        if (isImage && imageUrl) {
            previewContent = `<img src="${imageUrl}" alt="${file.name}" class="preview-image" onclick="openImageModal('${imageUrl}', '${file.name}', '${productId}')" onerror="handleImageError(this, '${productId}', '${file.name}')" loading="lazy">`;
        } else {
            previewContent = `<div class="file-icon"><i class="fas ${getFileIcon(file.name)}"></i></div>`;
        }
        
        fileItem.innerHTML = `
            <div class="file-checkbox">
                <input type="checkbox" id="file-${index}" onchange="updateSelection()" />
            </div>
            <div class="file-preview">
                ${previewContent}
            </div>
            <div class="file-name" title="${escapeHtml(file.name)}">${escapeHtml(truncateFilename(file.name, 40))}</div>
            <div class="file-type">${getFileType(file.name)}</div>
            <div class="file-dimensions">${file.dimensions || 'N/A'}</div>
            <div class="file-tags">
                ${file.tags ? file.tags.map(tag => `<span class="tag">${escapeHtml(tag)}</span>`).join('') : ''}
            </div>
        `;
        
        fileList.appendChild(fileItem);
    });
}

function updateFileGrid() {
    const fileGrid = getElement('fileGrid');
    if (!fileGrid) return;
    
    fileGrid.innerHTML = '';
    const productIdInput = getElement('productId');
    if (!productIdInput) return;
    
    const productId = productIdInput.value;
    
    currentFiles.forEach((file, index) => {
        const fileCard = document.createElement('div');
        fileCard.className = 'file-card';
        
        const isImage = isImageFile(file.name);
        const imageUrl = getImageUrl(file, productId);
        
        let previewContent;
        if (isImage && imageUrl) {
            previewContent = `<img src="${imageUrl}" alt="${file.name}" class="file-card-image" onclick="openImageModal('${imageUrl}', '${file.name}', '${productId}')" onerror="handleImageError(this, '${productId}', '${file.name}')" loading="lazy">`;
        } else {
            previewContent = `<div class="file-card-icon"><i class="fas ${getFileIcon(file.name)}"></i></div>`;
        }
        
        fileCard.innerHTML = `
            <div class="file-card-preview">
                ${previewContent}
            </div>
            <div class="file-card-content">
                <div class="file-card-header">
                    <div class="file-card-checkbox">
                        <input type="checkbox" id="grid-file-${index}" onchange="updateSelection()" />
                    </div>
                    <div class="file-card-name" title="${escapeHtml(file.name)}">${escapeHtml(truncateFilename(file.name, 30))}</div>
                </div>
                <div class="file-card-details">
                    <div>Type: ${getFileType(file.name)}</div>
                    ${file.dimensions ? `<div>Dimensions: ${escapeHtml(file.dimensions)}</div>` : ''}
                </div>
                ${file.tags && file.tags.length > 0 ? `
                    <div class="file-card-tags">
                        ${file.tags.slice(0, 3).map(tag => `<span class="file-card-tag">${escapeHtml(tag)}</span>`).join('')}
                        ${file.tags.length > 3 ? `<span class="file-card-tag">+${file.tags.length - 3}</span>` : ''}
                    </div>
                ` : ''}
            </div>
        `;
        
        fileGrid.appendChild(fileCard);
    });
}

function escapeHtml(text) {
    if (!text) return '';
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}

function truncateFilename(filename, maxLength) {
    if (!filename) return '';
    if (filename.length <= maxLength) return filename;
    const ext = filename.split('.').pop();
    const name = filename.slice(0, maxLength - ext.length - 4);
    return `${name}...${ext}`;
}

function handleImageError(img, productId, filename) {
    console.log('Image failed to load:', img.src);
    
    // Try alternative URL constructions
    const alternativeUrls = [
        `/direct-image/${productId}/${encodeURIComponent(filename)}`,
        `/direct-image/${productId}/${encodeURIComponent(filename.toLowerCase())}`,
        `/direct-image/${productId}/${encodeURIComponent(filename.replace(/\s+/g, '_'))}`,
        `${IMVU_IMAGE_BASE_URL}/${productId}/${encodeURIComponent(filename)}`,
        `${IMVU_IMAGE_BASE_URL}/${productId}/${encodeURIComponent(filename.toLowerCase())}`
    ];
    
    let currentAttempt = 0;
    
    function tryNextUrl() {
        if (currentAttempt < alternativeUrls.length) {
            const nextUrl = alternativeUrls[currentAttempt];
            console.log('Trying alternative URL:', nextUrl);
            img.src = nextUrl;
            currentAttempt++;
        } else {
            // All attempts failed, show file icon
            console.log('All image URL attempts failed for:', filename);
            const parent = img.parentElement;
            if (parent) {
                const fileIcon = document.createElement('div');
                fileIcon.className = 'file-icon';
                fileIcon.innerHTML = `<i class="fas ${getFileIcon(filename)}"></i>`;
                parent.innerHTML = '';
                parent.appendChild(fileIcon);
                img.onclick = null;
            }
        }
    }
    
    img.onerror = tryNextUrl;
    tryNextUrl();
}

function isImageFile(filename) {
    if (!filename) return false;
    const imageExtensions = ['.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.tiff', '.svg'];
    return imageExtensions.some(ext => filename.toLowerCase().endsWith(ext));
}

function getFileIcon(filename) {
    if (!filename) return 'fa-file';
    if (isImageFile(filename)) return 'fa-image';
    if (filename.endsWith('.pdf')) return 'fa-file-pdf';
    if (filename.endsWith('.doc') || filename.endsWith('.docx')) return 'fa-file-word';
    if (filename.endsWith('.zip') || filename.endsWith('.rar')) return 'fa-file-archive';
    if (filename.endsWith('.mp3') || filename.endsWith('.wav')) return 'fa-file-audio';
    if (filename.endsWith('.mp4') || filename.endsWith('.avi')) return 'fa-file-video';
    return 'fa-file';
}

function getFileType(filename) {
    if (!filename) return 'Unknown';
    const ext = filename.split('.').pop().toLowerCase();
    if (isImageFile(filename)) return 'Image';
    if (ext === 'pdf') return 'PDF';
    if (['doc', 'docx'].includes(ext)) return 'Document';
    if (['zip', 'rar', '7z'].includes(ext)) return 'Archive';
    if (['mp3', 'wav', 'ogg'].includes(ext)) return 'Audio';
    if (['mp4', 'avi', 'mov'].includes(ext)) return 'Video';
    return ext.toUpperCase();
}

function toggleView(view) {
    currentView = view;
    console.log('Switching to view:', view);
    
    // Update toggle buttons
    document.querySelectorAll('.toggle-btn').forEach(btn => {
        if (btn && btn.dataset) {
            const isActive = btn.dataset.view === view;
            btn.classList.toggle('active', isActive);
        }
    });
    
    // Show/hide views
    const listView = document.querySelector('.list-view');
    const gridView = document.querySelector('.grid-view');
    
    if (listView && gridView) {
        if (view === 'list') {
            listView.classList.remove('hidden');
            gridView.classList.add('hidden');
        } else {
            listView.classList.add('hidden');
            gridView.classList.remove('hidden');
        }
    }
    
    // Update selection count for current view
    updateSelectedCount();
}

function openImageModal(src, title, productId) {
    const modalTitle = getElement('modalTitle');
    const modalImage = getElement('modalImage');
    const modal = getElement('imageModal');
    
    if (modalTitle && modalImage && modal) {
        modalTitle.textContent = title;
        modalImage.src = src;
        modal.classList.remove('hidden');
        
        // Add loading indicator
        modalImage.style.opacity = '0.5';
        modalImage.onload = () => {
            modalImage.style.opacity = '1';
        };
    }
}

function closeModal() {
    const modal = getElement('imageModal');
    if (modal) {
        modal.classList.add('hidden');
    }
}

function updateSelection() {
    updateSelectedCount();
}

function updateSelectedCount() {
    const selectedCountElement = getElement('selectedCount');
    const downloadBtn = getElement('downloadBtn');
    
    if (!selectedCountElement || !downloadBtn) return;
    
    const selectedCount = document.querySelectorAll(`#${currentView === 'list' ? 'fileList' : 'fileGrid'} input[type="checkbox"]:checked`).length;
    selectedCountElement.textContent = `${selectedCount} file${selectedCount !== 1 ? 's' : ''} selected`;
    
    // Update download button state
    downloadBtn.disabled = selectedCount === 0;
}

function selectAll() {
    const checkboxes = document.querySelectorAll(`#${currentView === 'list' ? 'fileList' : 'fileGrid'} input[type="checkbox"]`);
    checkboxes.forEach(checkbox => {
        if (checkbox) checkbox.checked = true;
    });
    updateSelectedCount();
}

function deselectAll() {
    const checkboxes = document.querySelectorAll(`#${currentView === 'list' ? 'fileList' : 'fileGrid'} input[type="checkbox"]`);
    checkboxes.forEach(checkbox => {
        if (checkbox) checkbox.checked = false;
    });
    updateSelectedCount();
}

function toggleSelectAll(checked) {
    const checkboxes = document.querySelectorAll(`#${currentView === 'list' ? 'fileList' : 'fileGrid'} input[type="checkbox"]`);
    checkboxes.forEach(checkbox => {
        if (checkbox) checkbox.checked = checked;
    });
    updateSelectedCount();
}

function showProgress() {
    toggleVisibility('downloadProgressSection', true);
}

function hideProgress() {
    toggleVisibility('downloadProgressSection', false);
    if (progressInterval) {
        clearInterval(progressInterval);
        progressInterval = null;
    }
}

function updateProgressDisplay(progress) {
    const progressBar = getElement('downloadProgressBar');
    const progressText = getElement('downloadProgressText');
    const statusText = getElement('downloadStatus');
    const currentFileStatus = getElement('currentFileStatus');
    
    if (progressBar) {
        progressBar.style.width = `${progress.progress || 0}%`;
        progressBar.setAttribute('aria-valuenow', progress.progress || 0);
    }
    
    if (progressText) {
        progressText.textContent = `${Math.round(progress.progress || 0)}%`;
    }
    
    if (statusText) {
        if (progress.status === 'complete') {
            statusText.innerHTML = '<i class="fas fa-check-circle"></i> Download complete!';
            statusText.style.color = '#10b981';
        } else if (progress.status === 'error') {
            statusText.innerHTML = '<i class="fas fa-exclamation-triangle"></i> Error: ' + (progress.error || 'Unknown error');
            statusText.style.color = '#ef4444';
        } else {
            statusText.innerHTML = `<i class="fas fa-download"></i> Downloading: ${progress.completed || 0} of ${progress.total || 0} files`;
            statusText.style.color = '#e2e8f0';
        }
    }
    
    if (currentFileStatus && progress.current_file) {
        currentFileStatus.textContent = `Current file: ${truncateFilename(progress.current_file, 50)}`;
        currentFileStatus.style.display = 'block';
    } else if (currentFileStatus) {
        if (progress.status === 'complete') {
            currentFileStatus.textContent = 'All files downloaded successfully!';
        } else {
            currentFileStatus.style.display = 'none';
        }
    }
}

function checkDownloadProgress() {
    if (!currentDownloadSessionId) return;
    
    fetch(`/download-progress/${currentDownloadSessionId}`)
        .then(response => response.json())
        .then(data => {
            updateProgressDisplay(data);
            
            if (data.status === 'complete') {
                // Download complete
                clearInterval(progressInterval);
                progressInterval = null;
                showSuccess(`Successfully downloaded ${data.completed} files to the server!`);
                
                // Hide progress after 3 seconds
                setTimeout(() => {
                    hideProgress();
                }, 3000);
                
                currentDownloadSessionId = null;
            } else if (data.status === 'error') {
                clearInterval(progressInterval);
                progressInterval = null;
                showError(data.error || 'Download failed');
                setTimeout(() => {
                    hideProgress();
                }, 5000);
                currentDownloadSessionId = null;
            }
        })
        .catch(error => {
            console.error('Error checking progress:', error);
        });
}

function downloadSelected() {
    const selectedFiles = [];
    document.querySelectorAll(`#${currentView === 'list' ? 'fileList' : 'fileGrid'} input[type="checkbox"]:checked`).forEach(checkbox => {
        if (checkbox) {
            const index = checkbox.id.split('-').pop();
            if (currentFiles[index]) {
                selectedFiles.push(currentFiles[index].name);
            }
        }
    });
    
    if (selectedFiles.length === 0) {
        showError('Please select at least one file to download');
        return;
    }
    
    const productIdInput = getElement('productId');
    if (!productIdInput) return;
    
    const productId = productIdInput.value;
    
    // Show progress section
    showProgress();
    
    fetch('/download', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify({
            product_id: productId,
            selected_files: selectedFiles,
            session_id: currentSessionId
        })
    })
    .then(response => response.json())
    .then(data => {
        if (data.error) {
            throw new Error(data.error);
        }
        
        currentDownloadSessionId = data.download_session_id;
        
        // Start polling for progress
        if (progressInterval) {
            clearInterval(progressInterval);
        }
        progressInterval = setInterval(checkDownloadProgress, 500);
        
        // Initial progress check
        checkDownloadProgress();
    })
    .catch(error => {
        hideProgress();
        showError(error.message);
    });
}

function showError(message) {
    const errorMessage = getElement('error-message');
    const errorSection = getElement('error');
    
    if (errorMessage && errorSection) {
        errorMessage.textContent = message;
        errorSection.classList.remove('hidden');
        
        // Auto-hide after 5 seconds
        setTimeout(() => {
            if (errorSection && !errorSection.classList.contains('hidden')) {
                hideError();
            }
        }, 5000);
    }
}

function hideError() {
    const errorSection = getElement('error');
    if (errorSection) {
        errorSection.classList.add('hidden');
    }
}

function showSuccess(message) {
    const successMessage = getElement('success-message');
    const successSection = getElement('success');
    
    if (successMessage && successSection) {
        successMessage.textContent = message;
        successSection.classList.remove('hidden');
        
        // Auto-hide after 5 seconds
        setTimeout(() => {
            if (successSection && !successSection.classList.contains('hidden')) {
                hideSuccess();
            }
        }, 5000);
    }
}

function hideSuccess() {
    const successSection = getElement('success');
    if (successSection) {
        successSection.classList.add('hidden');
    }
}

// Initialize the page
document.addEventListener('DOMContentLoaded', function() {
    initDOMElements();
    
    // Add Enter key support for search
    const productIdInput = getElement('productId');
    if (productIdInput) {
        productIdInput.addEventListener('keypress', function(e) {
            if (e.key === 'Enter') {
                searchProduct();
            }
        });
    }
    
    // Close modal when clicking outside
    const modal = getElement('imageModal');
    if (modal) {
        modal.addEventListener('click', function(e) {
            if (e.target === this) {
                closeModal();
            }
        });
    }
    
    // Close modal with Escape key
    document.addEventListener('keydown', function(e) {
        if (e.key === 'Escape') {
            closeModal();
        }
    });
    
    // Log initialization
    console.log('IMVU Product Extractor initialized with dark theme and download progress');
    console.log('Image base URL:', IMVU_IMAGE_BASE_URL);
});