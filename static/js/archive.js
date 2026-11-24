let archiveItems = [];
let selectedArchiveItemId = null;
let currentArchiveItemObj = null;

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

        tr.innerHTML = `
            <td>${idx + 1}</td>
            <td>${nameHtml}</td>
            <td>${ratingBadge}</td>
            <td style="text-align: center;">
                <button class="btn-icon-edit" onclick="restoreArchiveItemById(${item.id}); event.stopPropagation();" title="Вернуть в рабочий список (2-я вкладка)">↩️</button>
            </td>
        `;
        tbody.appendChild(tr);
    });

    if (!selectedArchiveItemId || !filtered.some(x => x.id === selectedArchiveItemId)) {
        selectArchiveItem(filtered[0].id);
    } else {
        selectArchiveItem(selectedArchiveItemId);
    }
}

function selectArchiveItem(id) {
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

    const imgContainer = document.getElementById('archivePanelImageContainer');
    if (item.image) {
        imgContainer.innerHTML = `<img src="${item.image}" style="max-width: 100%; max-height: 100%; border-radius: 4px; object-fit: cover;" onerror="this.parentElement.innerHTML='<span style=\\'color:#6b7280; font-size:12px;\\'>Не удалось загрузить фото</span>'">`;
    } else {
        imgContainer.innerHTML = `<span style="color: #6b7280; font-size: 12px;">Изображение отсутствует</span>`;
    }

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

    document.getElementById('archivePanelTextContent').innerText = item.rating_comment || 'Описание отсутствует.';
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