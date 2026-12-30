let archiveItems = [];
let selectedArchiveItemId = null;
let currentArchiveItemObj = null;
let currentArchivePhotos = [];
let currentArchivePhotoIdx = 0;

async function loadArchiveData() {
    try {
        const res = await fetch('/api/archive');
        if (!res.ok) return;
        archiveItems = await res.json();
        renderArchiveTable();
    } catch (e) {
        console.error('Ошибка загрузки архива:', e);
    }
}

function renderArchiveGallery() {
    const imgContainer = document.getElementById('archivePanelImageContainer');
    const counterEl = document.getElementById('archivePhotoCounter');
    if (!imgContainer) return;

    if (!currentArchivePhotos.length) {
        imgContainer.innerHTML = `<span style="color: #6b7280; font-size: 12px;">Изображение отсутствует</span>`;
        if (counterEl) counterEl.innerText = '';
        return;
    }

    currentArchivePhotoIdx = ((currentArchivePhotoIdx % currentArchivePhotos.length) + currentArchivePhotos.length) % currentArchivePhotos.length;
    const currentUrl = currentArchivePhotos[currentArchivePhotoIdx];
    const hasMany = currentArchivePhotos.length > 1;

    const navHtml = hasMany ? `
        <button onclick="stepArchivePhoto(-1); event.stopPropagation();" style="position: absolute; left: 6px; top: 50%; transform: translateY(-50%); background: rgba(17,24,39,0.78); color: #fff; border: 1px solid rgba(255,255,255,0.2); border-radius: 50%; width: 28px; height: 28px; font-size: 16px; line-height: 1; cursor: pointer; padding: 0;">‹</button>
        <button onclick="stepArchivePhoto(1); event.stopPropagation();" style="position: absolute; right: 6px; top: 50%; transform: translateY(-50%); background: rgba(17,24,39,0.78); color: #fff; border: 1px solid rgba(255,255,255,0.2); border-radius: 50%; width: 28px; height: 28px; font-size: 16px; line-height: 1; cursor: pointer; padding: 0;">›</button>
    ` : '';

    imgContainer.innerHTML = `
        <img src="${currentUrl}" onclick="openPhotoLightbox(currentArchivePhotos, currentArchivePhotoIdx)" title="Нажмите для увеличения" style="max-width: 100%; max-height: 100%; border-radius: 4px; object-fit: cover; cursor: zoom-in;" onerror="this.parentElement.innerHTML='<span style=\\'color:#6b7280; font-size:12px;\\'>Не удалось загрузить фото</span>'">
        ${navHtml}
    `;

    if (counterEl) {
        counterEl.innerText = hasMany ? `Фото ${currentArchivePhotoIdx + 1} / ${currentArchivePhotos.length}` : '1 фото';
    }
}

function stepArchivePhoto(delta) {
    if (!currentArchivePhotos.length) return;
    currentArchivePhotoIdx += delta;
    renderArchiveGallery();
}

async function fetchMoreArchivePhotos() {
    if (!selectedArchiveItemId) return;
    const targetId = selectedArchiveItemId;
    const btn = document.getElementById('btnFetchMoreArchivePhotos');
    if (btn) {
        btn.disabled = true;
        btn.innerText = '⏳ Загрузка...';
    }
    try {
        const res = await fetch(`/api/evaluated/${targetId}/fetch_photos`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ mode: 'full' }),
        });
        if (res.ok && selectedArchiveItemId === targetId) {
            const data = await res.json();
            currentArchivePhotos = data.images || [];
            if (currentArchiveItemObj) {
                currentArchiveItemObj.images = currentArchivePhotos;
                currentArchiveItemObj.image = data.image || currentArchiveItemObj.image;
            }
            if (currentArchivePhotos.length > 1 && currentArchivePhotoIdx === 0) {
                currentArchivePhotoIdx = 1;
            }
            renderArchiveGallery();
        }
    } catch (e) {
        console.error('Ошибка загрузки галереи:', e);
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerText = '🖼 Ещё фото';
        }
    }
}

function renderArchiveTable() {
    const query = (document.getElementById('archiveSearchInput')?.value || '').trim().toLowerCase();
    const filterMode = document.getElementById('archiveFilterSelect')?.value || 'all';

    const filtered = archiveItems.filter(item => {
        const isRejected = item.rating_comment && item.rating_comment.startsWith('Отклонено:');
        const isImported = item.imported_list && item.imported_list.trim() !== '';
        const ratingVal = parseFloat(item.rating);
        const hasRating = !isNaN(ratingVal) && ratingVal > 0;

        if (filterMode === 'rated' && !hasRating) return false;
        if (filterMode === 'high' && (!hasRating || ratingVal < 7.5)) return false;
        if (filterMode === 'imported' && !isImported) return false;
        if (filterMode === 'rejected' && !isRejected) return false;

        if (query) {
            const haystack = [
                item.name,
                item.original_name,
                item.osm_location,
                item.search_region,
                item.address,
                item.imported_list
            ].filter(Boolean).join(' ').toLowerCase();
            if (!haystack.includes(query)) return false;
        }
        return true;
    });

    const badge = document.getElementById('archiveCountBadge');
    if (badge) badge.innerText = `${filtered.length} / ${archiveItems.length}`;

    const tbody = document.getElementById('archiveTableBody');
    if (!tbody) return;
    tbody.innerHTML = '';

    if (filtered.length === 0) {
        tbody.innerHTML = '<tr><td colspan="4" style="text-align:center; padding: 30px; color: #b0b3b8;">В архиве нет объектов по выбранному фильтру.</td></tr>';
        document.getElementById('archivePreviewPanel').style.display = 'none';
        return;
    }

    filtered.forEach((item, idx) => {
        const tr = document.createElement('tr');
        tr.id = `arch-row-${item.id}`;
        if (selectedArchiveItemId === item.id) {
            tr.classList.add('selected-row');
        }

        const isRejected = item.rating_comment && item.rating_comment.startsWith('Отклонено:');
        const isImported = item.imported_list && item.imported_list.trim() !== '';
        const isHidden = Number(item.hidden) === 1;
        if (isRejected) tr.style.opacity = '0.5';

        tr.onclick = (e) => {
            if (e.target.tagName === 'BUTTON' || e.target.tagName === 'A') return;
            selectArchiveItem(item.id);
        };

        const ratingVal = parseFloat(item.rating);
        let ratingBadge = `<span class="rating-none">-</span>`;
        if (!isNaN(ratingVal)) {
            let rClass = 'rating-low';
            if (ratingVal >= 8.0) rClass = 'rating-high';
            else if (ratingVal >= 6.5) rClass = 'rating-med';
            else if (ratingVal >= 4.5) rClass = 'rating-fair';
            ratingBadge = `<span class="rating-badge ${rClass}">★ ${ratingVal.toFixed(1)}</span>`;
        }

        let nameHtml = `<strong>${item.name}</strong>`;
        const subParts = [];
        if (item.original_name) subParts.push(`<span>${item.original_name}</span>`);
        const loc = item.osm_location || item.search_region || item.address;
        if (loc) subParts.push(`<span class="addr-part">📍 ${loc}</span>`);
        if (subParts.length > 0) {
            nameHtml += `<div class="item-sub-info">${subParts.join('<span class="sep">·</span>')}</div>`;
        }

        let statusHtml = '';
        if (isImported) {
            statusHtml += `<span class="imported-list-tag" style="display: inline-block; margin-right: 6px; margin-top: 3px;">📌 ${item.imported_list}</span>`;
        }
        if (isRejected) {
            statusHtml += `<span style="display: inline-block; background: rgba(107, 114, 128, 0.15); color: #9ca3af; font-size: 11px; padding: 2px 6px; border-radius: 4px; margin-top: 3px;">❌ Не интересно</span>`;
        }
        if (statusHtml) {
            nameHtml += `<div>${statusHtml}</div>`;
        }

        const restoreBtn = isHidden
            ? `<button class="btn-icon-edit" onclick="restoreArchiveItemById(${item.id}); event.stopPropagation();" title="Вернуть в рабочий список (2-я вкладка)">↩️</button>`
            : '';

        tr.innerHTML = `
            <td>${idx + 1}</td>
            <td>${nameHtml}</td>
            <td>${ratingBadge}</td>
            <td style="text-align: center;">${restoreBtn}</td>
        `;
        tbody.appendChild(tr);
    });

    if (!selectedArchiveItemId || !filtered.some(x => x.id === selectedArchiveItemId)) {
        selectArchiveItem(filtered[0].id);
    } else {
        selectArchiveItem(selectedArchiveItemId);
    }
}

async function selectArchiveItem(id) {
    selectedArchiveItemId = id;
    document.querySelectorAll('#archiveTableBody tr').forEach(tr => tr.classList.remove('selected-row'));
    const activeRow = document.getElementById(`arch-row-${id}`);
    if (activeRow) activeRow.classList.add('selected-row');

    const item = archiveItems.find(x => x.id === id);
    if (!item) return;
    currentArchiveItemObj = item;

    const panel = document.getElementById('archivePreviewPanel');
    panel.style.display = 'block';

    document.getElementById('archivePanelTitle').innerText = item.name + (item.original_name ? ` (${item.original_name})` : '');

    currentArchivePhotos = Array.isArray(item.images) && item.images.length
        ? item.images
        : (item.image ? [item.image] : []);
    currentArchivePhotoIdx = 0;
    renderArchiveGallery();

    const linksContainer = document.getElementById('archivePanelLinks');
    let linksHtml = '';
    if (item.url) {
        linksHtml += `<a href="${item.url}" target="_blank" style="color: #2d88ff; text-decoration: none; margin-right: 12px;">🔗 Страница на Trip.com</a>`;
    }
    if (item.lat && item.lon && item.lat !== 0.0) {
        const mapUrl = `https://www.google.com/maps?q=${item.lat},${item.lon}`;
        linksHtml += `<a href="${mapUrl}" target="_blank" style="color: #10b981; text-decoration: none;">🗺 Точка на карте (${item.lat.toFixed(4)}, ${item.lon.toFixed(4)})</a>`;
    }
    linksContainer.innerHTML = linksHtml;

    const ratingVal = parseFloat(item.rating);
    let ratingHtml = `<span style="color: #9ca3af;">Без оценки</span>`;
    if (!isNaN(ratingVal)) {
        let color = '#f87171';
        if (ratingVal >= 8.0) color = '#4ade80';
        else if (ratingVal >= 6.5) color = '#a3e635';
        else if (ratingVal >= 4.5) color = '#facc15';
        ratingHtml = `<strong style="color: ${color};">Рейтинг: ${ratingVal.toFixed(1)}</strong>`;
    }
    document.getElementById('archivePanelRating').innerHTML = ratingHtml;
    document.getElementById('archivePanelImportedBadge').innerText = item.imported_list ? `📌 ${item.imported_list}` : '';

    const logBtn = document.getElementById('btnViewArchiveScoreLog');
    if (logBtn) {
        logBtn.style.display = item.has_score_log ? 'inline-block' : 'none';
    }

    const restoreBtnBottom = document.querySelector('#archivePreviewPanel button[onclick="restoreSelectedArchiveItem()"]');
    if (restoreBtnBottom && restoreBtnBottom.parentElement) {
        restoreBtnBottom.parentElement.style.display = Number(item.hidden) === 1 ? 'flex' : 'none';
    }

    document.getElementById('archivePanelTextContent').innerText = item.rating_comment || 'Описание отсутствует.';

    // Подгружаем полную галерею из БД (images_json), если ещё не загружали
    if (!item.images) {
        try {
            const res = await fetch(`/api/evaluated/${id}`);
            if (res.ok && selectedArchiveItemId === id) {
                const fullItem = await res.json();
                item.images = fullItem.images || [];
                item.score_log = fullItem.score_log || '';
                if (item.images.length) {
                    currentArchivePhotos = item.images;
                    currentArchivePhotoIdx = 0;
                    renderArchiveGallery();
                }
            }
        } catch (e) {}
    }
}

async function openArchiveScoreLogModal() {
    if (!currentArchiveItemObj) return;
    const item = currentArchiveItemObj;

    let logText = item.score_log || '';
    if (!logText) {
        try {
            const res = await fetch(`/api/evaluated/${item.id}`);
            if (res.ok) {
                const fullItem = await res.json();
                logText = fullItem.score_log || '';
                item.score_log = logText;
            }
        } catch (e) {
            console.error('Ошибка загрузки лога оценки:', e);
        }
    }

    if (!logText) return;

    const modal = document.getElementById('scoreLogModal');
    const titleEl = document.getElementById('scoreLogModalTitle');
    const bodyEl = document.getElementById('scoreLogModalBody');
    if (!modal || !titleEl || !bodyEl) return;

    const titleText = item.name + (item.original_name ? ` (${item.original_name})` : '');
    titleEl.innerText = `📊 Лог оценки: ${titleText}`;
    bodyEl.textContent = logText;
    modal.style.display = 'flex';
}

function openAddAnchorFromArchive() {
    if (!currentArchiveItemObj) return;
    currentPanelItemObj = currentArchiveItemObj;
    openAddAnchorModal();
}

async function copyArchiveCommentText() {
    const textToCopy = currentArchiveItemObj?.rating_comment || '';
    if (!textToCopy) return;

    const btn = document.getElementById('btnCopyArchiveComment');
    const orig = btn.innerHTML;
    try {
        await navigator.clipboard.writeText(textToCopy);
        btn.innerHTML = '✓ Скопировано';
        btn.style.color = '#4ade80';
        setTimeout(() => { btn.innerHTML = orig; btn.style.color = ''; }, 1500);
    } catch (e) {}
}

async function restoreArchiveItemById(id) {
    const res = await fetch(`/api/evaluated/${id}/restore`, { method: 'POST' });
    if (res.ok) {
        if (selectedArchiveItemId === id) selectedArchiveItemId = null;
        await loadArchiveData();
        if (typeof loadEvaluatedData === 'function') loadEvaluatedData();
    }
}

async function restoreSelectedArchiveItem() {
    if (!selectedArchiveItemId) return;
    await restoreArchiveItemById(selectedArchiveItemId);
}