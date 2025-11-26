// DOM Elements
const urlInput = document.getElementById('urlInput');
const fetchBtn = document.getElementById('fetchBtn');
const loading = document.getElementById('loading');
const videoInfo = document.getElementById('videoInfo');
const videoTable = document.getElementById('videoTable').querySelector('tbody');
const audioTable = document.getElementById('audioTable').querySelector('tbody');
const progressSection = document.getElementById('progressSection');
const progressBar = document.getElementById('progressBar');
const progressText = document.getElementById('progressText');
const speedText = document.getElementById('speedText');
const etaText = document.getElementById('etaText');
const statusMessage = document.getElementById('statusMessage');

// Modal Elements
const modal = document.getElementById('customModal');
const modalTitle = document.getElementById('modalTitle');
const modalMessage = document.getElementById('modalMessage');
const modalCloseBtn = document.getElementById('modalCloseBtn');

// Tabs
const tabBtns = document.querySelectorAll('.tab-btn');
const tabContents = document.querySelectorAll('.tab-content');

tabBtns.forEach(btn => {
    btn.addEventListener('click', () => {
        tabBtns.forEach(b => b.classList.remove('active'));
        tabContents.forEach(c => c.classList.remove('active'));
        btn.classList.add('active');
        document.getElementById(`${btn.dataset.tab}Tab`).classList.add('active');
    });
});

// Modal Logic
function showModal(title, message) {
    modalTitle.textContent = title;
    modalMessage.textContent = message;
    modal.classList.remove('hidden');
}

modalCloseBtn.addEventListener('click', () => {
    modal.classList.add('hidden');
});

// Close modal on outside click
modal.addEventListener('click', (e) => {
    if (e.target === modal) {
        modal.classList.add('hidden');
    }
});

// Fetch Info
fetchBtn.addEventListener('click', async () => {
    const url = urlInput.value.trim();
    if (!url) return showModal('Error', 'Please enter a URL');

    loading.classList.remove('hidden');
    videoInfo.classList.add('hidden');
    progressSection.classList.add('hidden');

    try {
        const res = await fetch('/api/info', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url })
        });
        const data = await res.json();

        if (data.error) {
            throw new Error(data.error);
        }

        displayInfo(data);
    } catch (err) {
        showModal('Error', 'Error fetching info: ' + err.message);
    } finally {
        loading.classList.add('hidden');
    }
});

function displayInfo(data) {
    document.getElementById('thumbnail').src = data.thumbnail;
    document.getElementById('videoTitle').textContent = data.title;
    document.getElementById('videoDuration').textContent = `Duration: ${formatDuration(data.duration)}`;

    populateTable(videoTable, data.video_formats, false);
    populateTable(audioTable, data.audio_formats, true);

    videoInfo.classList.remove('hidden');
}

function populateTable(tbody, formats, isAudioOnly) {
    tbody.innerHTML = '';
    formats.forEach(f => {
        const tr = document.createElement('tr');

        const size = f.filesize ? formatSize(f.filesize) : (f.filesize_approx ? '~' + formatSize(f.filesize_approx) : 'N/A');
        const res = f.height ? `${f.height}p` : 'Audio';
        const fps = f.fps || '-';
        const ext = f.ext;

        tr.innerHTML = `
            <td>${res}</td>
            ${!isAudioOnly ? `<td>${fps}</td>` : ''}
            <td>${ext}</td>
            <td>${size}</td>
            <td>
                <button class="btn sm primary" onclick="startDownload('${f.format_id}', ${isAudioOnly})">
                    Download
                </button>
            </td>
        `;
        tbody.appendChild(tr);
    });
}

async function startDownload(formatId, audioOnly) {
    const url = urlInput.value.trim();

    videoInfo.classList.add('hidden');
    progressSection.classList.remove('hidden');
    resetProgress();

    try {
        await fetch('/api/download', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                url,
                format_id: formatId,
                audio_only: audioOnly
            })
        });
    } catch (err) {
        statusMessage.textContent = 'Error starting download: ' + err.message;
    }
}

function resetProgress() {
    progressBar.style.width = '0%';
    progressText.textContent = '0%';
    speedText.textContent = '';
    etaText.textContent = '';
    statusMessage.textContent = 'Starting download...';
}

function formatSize(bytes) {
    if (bytes === 0) return '0 B';
    const k = 1024;
    const sizes = ['B', 'KB', 'MB', 'GB', 'TB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + ' ' + sizes[i];
}

function formatDuration(seconds) {
    if (!seconds) return '00:00';
    const h = Math.floor(seconds / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    const s = Math.floor(seconds % 60);

    if (h > 0) {
        return `${h}:${m.toString().padStart(2, '0')}:${s.toString().padStart(2, '0')}`;
    }
    return `${m}:${s.toString().padStart(2, '0')}`;
}

// Fast Download
const fastBtn = document.getElementById('fastBtn');

fastBtn.addEventListener('click', async () => {
    const url = urlInput.value.trim();
    if (!url) return showModal('Error', 'Please enter a URL');

    // Check if we have info displayed, if not fetch it first
    if (videoInfo.classList.contains('hidden')) {
        loading.classList.remove('hidden');
        try {
            const res = await fetch('/api/info', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ url })
            });
            const data = await res.json();
            if (data.error) throw new Error(data.error);
            displayInfo(data);
        } catch (err) {
            loading.classList.add('hidden');
            return showModal('Error', 'Could not fetch video info: ' + err.message);
        } finally {
            loading.classList.add('hidden');
        }
    }

    // Show starting message
    showModal('Starting Download', 'Your download is starting... The file will be saved to your browser downloads.');

    // Small delay to let the modal appear before redirecting
    setTimeout(() => {
        window.location.href = `/api/stream_download?url=${encodeURIComponent(url)}`;
    }, 1000);
});

// Cancel Download
const cancelBtn = document.getElementById('cancelBtn');

cancelBtn.addEventListener('click', async () => {
    try {
        statusMessage.textContent = 'Cancelling...';
        await fetch('/api/cancel', { method: 'POST' });
    } catch (err) {
        showModal('Error', 'Could not cancel download: ' + err.message);
    }
});

// WebSocket for progress
const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
const ws = new WebSocket(`${protocol}//${window.location.host}/api/ws/progress`);

ws.onmessage = (event) => {
    const data = JSON.parse(event.data);

    if (data.status === 'downloading') {
        const pct = data._percent_str || '0%';
        const speed = data._speed_str || '';
        const eta = data._eta_str || '';

        progressBar.style.width = pct;
        progressText.textContent = pct;
        speedText.textContent = speed;
        etaText.textContent = `ETA: ${eta}`;
        statusMessage.textContent = `Downloading... ${data.filename || ''}`;
    } else if (data.status === 'finished') {
        progressBar.style.width = '100%';
        progressText.textContent = '100%';
        statusMessage.textContent = 'Processing...';
    } else if (data.status === 'finished_all') {
        statusMessage.textContent = data.message;

        // Trigger browser download if URL is provided
        if (data.download_url) {
            const link = document.createElement('a');
            link.href = data.download_url;
            link.download = ''; // Let browser handle filename
            document.body.appendChild(link);
            link.click();
            document.body.removeChild(link);
        }

        showModal('Download Complete', 'File should start downloading now.');
        // Optional: Reset UI after a delay
        setTimeout(() => {
            progressSection.classList.add('hidden');
            videoInfo.classList.remove('hidden');
        }, 2000);
    } else if (data.status === 'cancelled') {
        statusMessage.textContent = 'Download cancelled.';
        statusMessage.style.color = 'var(--text-secondary)';
        setTimeout(() => {
            progressSection.classList.add('hidden');
            videoInfo.classList.remove('hidden');
        }, 1500);
    } else if (data.error) {
        statusMessage.textContent = `Error: ${data.error}`;
        statusMessage.style.color = 'var(--error-color)';
    }
};
