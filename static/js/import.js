let placesItems = [];
let selectedImportId = null;
let currentImportItemObj = null;
let pollTimer = null;
let shouldStop = false;
let currentImportPhotos = [];
let currentImportPhotoIdx = 0;

function stripAuditBlock(rawText) {
    if (!rawText) return '';
    const splitMatch = rawText.match(
        /\n\s*(?:={2,}\s*(?:AUDIT|АУДИТ)\s*={0,}|-{3,}\s*\**\s*(?:AUDIT|АУДИТ)\s*\**-{0,}|#{1,3}\s*\**\s*(?:AUDIT|АУДИТ)\s*\**|\*{2}\s*(?:AUDIT|АУДИТ)\s*\*{2})/i
    );
    const cleanPart = splitMatch ? rawText.slice(0, splitMatch.index) : rawText;
    return cleanPart.trim();
}

function getImportItemPhotos(item) {
    if (!item) return [];
    const list = [];
    const pushUnique = (u) => {
        if (typeof u === 'string' && u.trim() && !list.includes(u.trim())) {
            list.push(u.trim());
        }
    };
    pushUnique(item.image);
    if (Array.isArray(item.images)) {
        item.images.forEach(pushUnique);
    } else if (typeof item.images_json === 'string' && item.images_json.trim()) {
        try {
            const parsed = JSON.parse(item.images_json);
            if (Array.isArray(parsed)) parsed.forEach(pushUnique);
        } catch (e) {}
    }
    return list;
}

function renderImportGallery() {
    const imgContainer = document.getElementById('importPanelImageContainer');
    const counterEl = document.getElementById('importPhotoCounter');
    if (!imgContainer) return;

    const total = currentImportPhotos.length;
    if (total === 0) {
        imgContainer.innerHTML = `<span style="color: #6b7280; font-size: 12px;">Изображение отсутствует</span>`;
        if (counterEl) counterEl.innerText = '';
        return;
    }

    if (currentImportPhotoIdx < 0) currentImportPhotoIdx = total - 1;
    if (currentImportPhotoIdx >= total) currentImportPhotoIdx = 0;

    const activeUrl = currentImportPhotos[currentImportPhotoIdx];
    const navButtons = total > 1
        ? `
            <button type="button" onclick="stepImportPhoto(-1); event.stopPropagation();" style="position: absolute; left: 8px; top: 50%; transform: translateY(-50%); width: 28px; height: 28px; min-width: 28px; padding: 0; margin: 0; box-sizing: border-box; display: flex; align-items: center; justify-content: center; background: rgba(24, 25, 26, 0.8); color: #fff; border: 1px solid #4b5563; border-radius: 50%; font-size: 18px; line-height: 1; cursor: pointer;">‹</button>
            <button type="button" onclick="stepImportPhoto(1); event.stopPropagation();" style="position: absolute; right: 8px; top: 50%; transform: translateY(-50%); width: 28px; height: 28px; min-width: 28px; padding: 0; margin: 0; box-sizing: border-box; display: flex; align-items: center; justify-content: center; background: rgba(24, 25, 26, 0.8); color: #fff; border: 1px solid #4b5563; border-radius: 50%; font-size: 18px; line-height: 1; cursor: pointer;">›</button>
        `
        : '';

    imgContainer.innerHTML = `
        <img src="${activeUrl}"
             onclick="openImportPhotoLightbox()"
             title="Нажмите, чтобы открыть во весь экран"
             style="max-width: 100%; max-height: 100%; border-radius: 4px; object-fit: cover; cursor: zoom-in;"
             onerror="this.style.opacity='0.35'">
        ${navButtons}
    `;

    if (counterEl) {
        counterEl.innerText = total > 1 ? `Фото ${currentImportPhotoIdx + 1} из ${total}` : 'Фото 1 из 1';
    }
}

function stepImportPhoto(delta) {
    if (currentImportPhotos.length <= 1) return;
    currentImportPhotoIdx += delta;
    renderImportGallery();
}

function openImportPhotoLightbox() {
    if (currentImportPhotos.length === 0) return;
    if (typeof openPhotoLightbox === 'function') {
        openPhotoLightbox(currentImportPhotos, currentImportPhotoIdx);
    } else {
        window.open(currentImportPhotos[currentImportPhotoIdx], '_blank');
    }
}

function getImportStatusPresentation(item) {
    const rawStatus = item.status || 'В очереди';
    const rawMsg = (item.error || item.message || item.status_message || '').trim();
    const hasNoteWarning = rawStatus.includes('⚠') || rawMsg.includes('⚠') || /не подтверждена|проверить/i.test(rawMsg);

    if (rawStatus === 'Ошибка') {
        return {
            badgeClass: 'status-error',
            displayText: 'Ошибка',
            tooltip: rawMsg,
            isSoftAmber: false,
            isWarning: false
        };
    }
    if (rawStatus === 'Отменено') {
        return {
            badgeClass: 'status-cancelled',
            displayText: 'Отменено',
            tooltip: '',
            isSoftAmber: false,
            isWarning: false
        };
    }
    if (hasNoteWarning) {
        return {
            badgeClass: '',
            displayText: '⚠ Проверить заметку',
            tooltip: rawMsg || rawStatus,
            isSoftAmber: true,
            isWarning: true
        };
    }
    if (rawStatus === 'Готово' || rawStatus === 'Уже есть') {
        return {
            badgeClass: 'status-done',
            displayText: rawStatus,
            tooltip: '',
            isSoftAmber: false,
            isWarning: false
        };
    }
    if (rawStatus !== 'В очереди') {
        return {
            badgeClass: '',
            displayText: rawStatus,
            tooltip: '',
            isSoftAmber: true,
            isWarning: false
        };
    }
    return {
        badgeClass: 'status-queue',
        displayText: 'В очереди',
        tooltip: '',
        isSoftAmber: false,
        isWarning: false
    };
}

function showImportErrorModal(id, event) {
    if (event) event.stopPropagation();
    const item = placesItems.find(x => x.id === id);
    if (!item) return;
    const st = getImportStatusPresentation(item);
    const msg = (st.tooltip || item.error || item.message || item.status_message || item.status || '').trim();
    if (!msg) return;

    showModal({
        title: `${st.displayText}: ${item.name || ''}`,
        body: msg,
        confirmText: 'Закрыть',
        confirmClass: 'btn-modal-cancel',
        singleButton: true,
        onConfirm: () => {}
    });
}

async function copyImportCommentText() {
    const el = document.getElementById('importPanelTextContent');
    const rawText = (typeof currentImportItemObj !== 'undefined' && currentImportItemObj?.rating_comment)
        ? currentImportItemObj.rating_comment
        : (el ? el.innerText : '');

    if (!rawText || rawText.trim() === 'Выберите объект из таблицы слева.') {
        return;
    }

    const textToCopy = stripAuditBlock(rawText);
    if (!textToCopy) return;

    const btn = document.getElementById('btnCopyImportComment');
    const originalHtml = btn ? btn.innerHTML : '';

    const showCopied = () => {
        if (!btn) return;
        btn.innerHTML = '✓ Скопировано';
        btn.style.color = '#4ade80';
        setTimeout(() => {
            btn.innerHTML = originalHtml;
            btn.style.color = '';
        }, 1500);
    };

    try {
        await navigator.clipboard.writeText(textToCopy);
        showCopied();
    } catch (err) {
        const textarea = document.createElement('textarea');
        textarea.value = textToCopy;
        textarea.style.position = 'fixed';
        textarea.style.opacity = '0';
        document.body.appendChild(textarea);
        textarea.select();
        document.execCommand('copy');
        document.body.removeChild(textarea);
        showCopied();
    }
}

async function loadPlacesData(reloadFromFile = false) {
    const url = reloadFromFile ? '/api/places?reload=true' : '/api/places';
    const res = await fetch(url);
    placesItems = await res.json();
    renderPlacesTable(placesItems);
}

function renderPlacesTable(items) {
    const remainingCount = items.filter(x => x.status === 'В очереди' || x.status === 'Ошибка').length;
    document.getElementById('counter').innerText = `Осталось в очереди: ${remainingCount}`;
    const tbody = document.getElementById('placesTable');
    tbody.innerHTML = '';

    if (items.length === 0) {
        tbody.innerHTML = '<tr><td colspan="5" style="text-align:center; padding: 30px; color: #b0b3b8;">Очередь импорта пуста. Перенесите объекты со вкладки №2!</td></tr>';
        document.getElementById('importPreviewPanel').style.display = 'none';
        return;
    }

    items.forEach((item, idx) => {
        const tr = document.createElement('tr');
        tr.id = `import-row-${item.id}`;
        if (selectedImportId === item.id) {
            tr.classList.add('selected-row');
        }

        tr.onclick = (e) => {
            if (e.target.tagName === 'INPUT' || e.target.tagName === 'BUTTON' || e.target.tagName === 'A' || e.target.tagName === 'TEXTAREA') return;
            selectImportItem(item.id);
        };

        const st = getImportStatusPresentation(item);

        const itemName = (item.name || '').replace(/'/g, "\\'");
        let nameHtml = `<strong>${item.name}</strong>`;
        let subParts = [];

        if (item.original_name) {
            subParts.push(`<span>${item.original_name}</span>`);
        }
        if (item.address && item.address.trim() !== '') {
            subParts.push(`<span class="addr-part" title="${item.address}">📍 ${item.address}</span>`);
        }

        if (subParts.length > 0) {
            nameHtml += `<div class="item-sub-info">${subParts.join('<span class="sep">·</span>')}</div>`;
        }

        if (item.url) {
            nameHtml += ` <a href="${item.url}" target="_blank" title="Открыть на Trip.com" style="font-size: 12px; color: #2d88ff; text-decoration: none; margin-left: 6px;">🔗 [Trip]</a>`;
        }

        const ratingVal = parseFloat(item.rating);
        let ratingBadge = `<span class="rating-none">-</span>`;
        if (!isNaN(ratingVal)) {
            let rClass = 'rating-med';
            if (ratingVal >= 7.0) rClass = 'rating-high';
            else if (ratingVal < 4.0) rClass = 'rating-low';
            ratingBadge = `<span class="rating-badge ${rClass}">★ ${ratingVal.toFixed(1)}</span>`;
        }

        const isClickableError = (st.displayText === 'Ошибка' || st.isWarning) && Boolean(st.tooltip || item.error);
        const amberStyle = st.isSoftAmber
            ? ` style="background: rgba(245, 158, 11, 0.14); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.35);${isClickableError ? ' cursor: pointer;' : ''}"`
            : (isClickableError ? ` style="cursor: pointer;"` : '');
        const titleAttr = st.tooltip ? ` title="${escapeHtml(st.tooltip)}"` : '';
        const clickAttr = isClickableError ? ` onclick="showImportErrorModal(${item.id}, event)"` : '';

        let statusHtml = `<span class="status-badge ${st.badgeClass}" id="status-${item.id}"${amberStyle}${titleAttr}${clickAttr}>${st.displayText}</span>`;
        if (st.displayText === 'Ошибка' && item.error) {
            statusHtml += ` <span style="font-size: 12px; color: #f87171; cursor: pointer; margin-left: 4px;" title="${escapeHtml(item.error)}" onclick="showImportErrorModal(${item.id}, event)">⚠️</span>`;
        }

        tr.innerHTML = `
            <td>${idx + 1}</td>
            <td>${nameHtml}</td>
            <td>${ratingBadge}</td>
            <td>${statusHtml}</td>
            <td class="col-delete">
                <button class="btn-delete" onclick="confirmDeletePlace(${item.id}, '${itemName}'); event.stopPropagation();" title="Удалить из очереди">
                    <svg viewBox="0 0 24 24"><path d="M6 19c0 1.1.9 2 2 2h8c1.1 0 2-.9 2-2V7H6v12zM19 4h-3.5l-1-1h-5l-1 1H5v2h14V4z"/></svg>
                </button>
            </td>
        `;
        tbody.appendChild(tr);
    });

    if (!selectedImportId && items.length > 0) {
        selectImportItem(items[0].id);
    } else if (selectedImportId) {
        selectImportItem(selectedImportId);
    }
}

async function selectImportItem(id) {
    selectedImportId = id;
    toggleEditImportList(false);

    document.querySelectorAll('#placesTable tr').forEach(tr => tr.classList.remove('selected-row'));
    const activeRow = document.getElementById(`import-row-${id}`);
    if (activeRow) activeRow.classList.add('selected-row');

    const target = placesItems.find(x => x.id === id);
    if (!target) return;
    currentImportItemObj = target;

    const panel = document.getElementById('importPreviewPanel');
    panel.style.display = 'block';

    document.getElementById('importPanelTitle').innerText = target.name + (target.original_name ? ` (${target.original_name})` : '');
    
    if (!target.search_query) {
        let qParts = [];
        if (target.original_name) qParts.push(target.original_name);
        if (target.name) qParts.push(target.name);
        target.search_query = qParts.join(' ');
    }
    document.getElementById('importSearchQueryInput').value = target.search_query;

    const addrDiv = document.getElementById('importPanelAddress');
    if (target.address && target.address.trim() !== '') {
        addrDiv.innerHTML = `📍 <strong>Адрес:</strong> ${target.address}`;
        addrDiv.style.display = 'block';
    } else {
        addrDiv.style.display = 'none';
    }

    const errDiv = document.getElementById('importPanelError');
    if (errDiv) {
        const stInfo = getImportStatusPresentation(target);
        const errText = (stInfo.tooltip || target.error || '').trim();
        if (errText && (stInfo.displayText === 'Ошибка' || stInfo.isWarning)) {
            errDiv.innerText = `${stInfo.displayText === 'Ошибка' ? 'Ошибка импорта' : 'Предупреждение'}:\n${errText}`;
            errDiv.style.display = 'block';
            if (stInfo.isWarning) {
                errDiv.style.background = 'rgba(245, 158, 11, 0.12)';
                errDiv.style.borderColor = 'rgba(245, 158, 11, 0.35)';
                errDiv.style.color = '#fcd34d';
            } else {
                errDiv.style.background = 'rgba(239, 68, 68, 0.12)';
                errDiv.style.borderColor = 'rgba(239, 68, 68, 0.35)';
                errDiv.style.color = '#fca5a5';
            }
        } else {
            errDiv.style.display = 'none';
            errDiv.innerText = '';
        }
    }

    const historyContainer = document.getElementById('importPanelImportHistory');
    if (target.imported_list && target.imported_list.trim() !== '') {
        const listsArray = target.imported_list.split(',').map(l => l.trim()).filter(Boolean);
        let listsHtml = listsArray.map(l => `<div style="margin-bottom: 2px;">📌 ${l}</div>`).join('');
        historyContainer.innerHTML = listsHtml;
    } else {
        historyContainer.innerHTML = `<span style="color: #9ca3af;">Объект еще не добавлялся ни в один список карт.</span>`;
    }

    currentImportPhotos = getImportItemPhotos(target);
    currentImportPhotoIdx = 0;
    renderImportGallery();

    const linksContainer = document.getElementById('importPanelLinks');
    let linksHtml = '';
    if (target.url) {
        linksHtml += `<a href="${target.url}" target="_blank" style="color: #2d88ff; text-decoration: none; margin-right: 12px;">🔗 Страница на Trip.com</a>`;
    }
    if (target.lat && target.lon && target.lat !== 0.0) {
        const mapUrl = `https://www.google.com/maps?q=${target.lat},${target.lon}`;
        linksHtml += `<a href="${mapUrl}" target="_blank" style="color: #10b981; text-decoration: none;">🗺 Точка на карте</a>`;
    }
    linksContainer.innerHTML = linksHtml;

    document.getElementById('importPanelTargetListName').innerText = target.list_name || 'Хочу посетить';
    document.getElementById('importPanelTargetListInput').value = target.list_name || 'Хочу посетить';

    const rawComment = target.rating_comment || '';
    const cleanComment = stripAuditBlock(rawComment);
    document.getElementById('importPanelTextContent').innerText = cleanComment || 'Описание отсутствует.';

    const procBtn = document.getElementById('importPanelProcessBtn');
    if (target.status === 'Выполняется...') {
        procBtn.disabled = true;
        procBtn.innerText = '⏳ Добавление в Maps...';
    } else {
        procBtn.disabled = false;
        procBtn.innerText = '▶ Добавить объект на Google Maps';
    }
}

async function saveImportSearchQuery() {
    if (!selectedImportId) return;
    const inputEl = document.getElementById('importSearchQueryInput');
    const newQuery = inputEl.value.trim();
    if (!newQuery) return;

    const btn = document.querySelector('#importSearchQueryInput + button');
    btn.disabled = true;

    try {
        const res = await fetch(`/api/places/${selectedImportId}/update`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ search_query: newQuery })
        });

        if (res.ok) {
            if (currentImportItemObj) {
                currentImportItemObj.search_query = newQuery;
                currentImportItemObj.validated_url = '';
                currentImportItemObj.last_search_query = '';
            }
            await loadPlacesData(true);
            const oldText = btn.innerText;
            btn.innerText = '✔';
            setTimeout(() => btn.innerText = oldText, 1000);
        } else {
            alert('Ошибка при сохранении поискового запроса');
        }
    } finally {
        btn.disabled = false;
    }
}

function toggleEditImportList(show) {
    document.getElementById('importTargetDisplayRow').style.display = show ? 'none' : 'flex';
    document.getElementById('importTargetEditRow').style.display = show ? 'block' : 'none';
    if (show) {
        const inp = document.getElementById('importPanelTargetListInput');
        inp.value = currentImportItemObj ? (currentImportItemObj.list_name || 'Хочу посетить') : '';
        inp.focus();
    }
}

async function saveImportListEdit() {
    if (!selectedImportId) return;
    const newList = document.getElementById('importPanelTargetListInput').value.trim() || 'Хочу посетить';

    const res = await fetch(`/api/places/${selectedImportId}/update`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ list_name: newList })
    });

    if (res.ok) {
        if (currentImportItemObj) currentImportItemObj.list_name = newList;
        document.getElementById('importPanelTargetListName').innerText = newList;
        toggleEditImportList(false);
        loadPlacesData(true);
    } else {
        alert('Ошибка при изменении списка');
    }
}

async function processSelectedImportItem() {
    if (!selectedImportId) return;

    const currentInputQuery = document.getElementById('importSearchQueryInput').value.trim();
    if (currentInputQuery && currentImportItemObj && currentInputQuery !== currentImportItemObj.search_query) {
        await saveImportSearchQuery();
    }

    startStatusPolling();
    const procBtn = document.getElementById('importPanelProcessBtn');
    procBtn.disabled = true;
    procBtn.innerText = '⏳ Добавление в Maps...';
    try { 
        await fetch(`/api/process/${selectedImportId}`, { method: 'POST' }); 
    } finally { 
        stopStatusPolling(); 
        await loadPlacesData(true); 
    }
}

function confirmDeletePlace(id, name) {
    showModal({
        title: "Удаление объекта", body: `Удалить «${name}» из очереди импорта? (В базе данных на 2-й вкладке он останется)`, confirmText: "Удалить",
        onConfirm: async () => { await fetch(`/api/places/${id}`, { method: 'DELETE' }); await loadPlacesData(true); }
    });
}

function startStatusPolling() {
    if (!pollTimer) {
        pollTimer = setInterval(async () => {
            try {
                const res = await fetch('/api/places');
                const items = await res.json();
                placesItems = items;
                const remainingCount = items.filter(x => x.status === 'В очереди' || x.status === 'Ошибка').length;
                document.getElementById('counter').innerText = `Осталось в очереди: ${remainingCount}`;

                items.forEach(item => {
                    const statusSpan = document.getElementById(`status-${item.id}`);
                    if (statusSpan && item.status !== 'В очереди') {
                        const st = getImportStatusPresentation(item);
                        const hasDetails = (st.displayText === 'Ошибка' || st.isWarning) && Boolean(st.tooltip || item.error);
                        statusSpan.innerText = st.displayText;
                        statusSpan.className = `status-badge ${st.badgeClass}`;
                        if (st.isSoftAmber) {
                            statusSpan.style.background = 'rgba(245, 158, 11, 0.14)';
                            statusSpan.style.color = '#fbbf24';
                            statusSpan.style.border = '1px solid rgba(245, 158, 11, 0.35)';
                            statusSpan.title = st.tooltip;
                        } else {
                            statusSpan.style.background = '';
                            statusSpan.style.color = '';
                            statusSpan.style.border = '';
                            statusSpan.title = st.tooltip || '';
                        }
                        statusSpan.style.cursor = hasDetails ? 'pointer' : '';
                        statusSpan.onclick = hasDetails ? (e) => showImportErrorModal(item.id, e) : null;
                    }
                });
            } catch (e) { console.error(e); }
        }, 400);
    }
}

function stopStatusPolling() {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
}

async function startBatch() {
    shouldStop = false;
    document.getElementById('btnStartAll').disabled = true;
    document.getElementById('btnStop').disabled = false;
    startStatusPolling();

    try {
        while (!shouldStop) {
            const res = await fetch('/api/places');
            const items = await res.json();
            if (shouldStop) break;

            const nextItem = items.find(x => x.status === 'В очереди');
            if (!nextItem) break;

            await fetch(`/api/process/${nextItem.id}`, { method: 'POST' });
            await loadPlacesData(true);
            if (shouldStop) break;
            await new Promise(r => setTimeout(r, 1000));
        }
    } finally {
        shouldStop = false;
        stopStatusPolling();
        document.getElementById('btnStartAll').disabled = false;
        document.getElementById('btnStop').disabled = true;
        await loadPlacesData(true);
    }
}

async function stopBatch() {
    shouldStop = true;
    await fetch('/api/stop', { method: 'POST' });
    await loadPlacesData(true);
}