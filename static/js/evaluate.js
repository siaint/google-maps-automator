let evaluatedItems = [];
let selectedTableItemId = null;   // Выделенная строка в таблице слева
let selectedPanelItemId = null;   // Объект, открытый в правой карточке
let currentPanelItemObj = null;
let panelBackStack = [];          // История переходов по соседним объектам [{ id, name }]
let isBatchRating = false;

const GUIDE_MODEL_STORAGE_KEY = 'selected_guide_model';

async function initGuideModelSelector() {
    const sel = document.getElementById('guideModelSelect');
    if (!sel) return;
    try {
        const res = await fetch('/api/ai/models');
        if (!res.ok) return;
        const data = await res.json();
        const models = data.models || [];
        const saved = localStorage.getItem(GUIDE_MODEL_STORAGE_KEY) || data.default || '';

        if (models.length > 0) {
            sel.innerHTML = models.map(m =>
                `<option value="${m.id}" ${m.id === saved ? 'selected' : ''}>${m.label}</option>`
            ).join('');
        }
    } catch (e) {
        console.error('Ошибка загрузки списка моделей:', e);
    }
}

function saveSelectedGuideModel() {
    const sel = document.getElementById('guideModelSelect');
    if (sel && sel.value) {
        localStorage.setItem(GUIDE_MODEL_STORAGE_KEY, sel.value);
    }
}

document.addEventListener('DOMContentLoaded', () => {
    initGuideModelSelector();
    refreshAnchorsCount();
});

async function loadEvaluatedData() {
    const res = await fetch('/api/evaluated');
    evaluatedItems = await res.json();
    renderEvaluatedTable(evaluatedItems);
}

function renderEvaluatedTable(items) {
    const hideRejected = document.getElementById('hideRejectedCheck').checked;
    const hideImported = document.getElementById('hideImportedCheck').checked;

    const displayItems = items.filter(item => {
        const isRejected = item.rating_comment && item.rating_comment.startsWith('Отклонено:');
        const isImported = item.imported_list && item.imported_list.trim() !== '';

        if (hideRejected && isRejected) return false;
        if (hideImported && isImported) return false;
        return true;
    });

    const tbody = document.getElementById('evaluatedTableBody');
    tbody.innerHTML = '';

    if (displayItems.length === 0) {
        tbody.innerHTML = '<tr><td colspan="4" style="text-align:center; padding: 30px; color: #b0b3b8;">Нет объектов для отображения.</td></tr>';
        document.getElementById('previewPanel').style.display = 'none';
        return;
    }

    displayItems.forEach((item, idx) => {
        const tr = document.createElement('tr');
        tr.id = `eval-row-${item.id}`;
        if (selectedTableItemId === item.id) {
            tr.classList.add('selected-row');
        }

        const isRejected = item.rating_comment && item.rating_comment.startsWith('Отклонено:');
        const isImported = item.imported_list && item.imported_list.trim() !== '';

        if (isRejected) {
            tr.style.opacity = '0.4';
        } else if (isImported) {
            tr.style.opacity = '0.7';
        }
        
        tr.onclick = (e) => {
            if (e.target.tagName === 'INPUT' || e.target.tagName === 'BUTTON' || e.target.tagName === 'A' || e.target.tagName === 'TEXTAREA') return;
            selectTableItem(item.id);
        };

        const ratingVal = parseFloat(item.rating);
        let ratingBadge = `<span class="rating-none">-</span>`;
        if (!isNaN(ratingVal)) {
            let rClass = 'rating-low';
            if (ratingVal >= 8.0) {
                rClass = 'rating-high';
            } else if (ratingVal >= 6.5) {
                rClass = 'rating-med';
            } else if (ratingVal >= 4.5) {
                rClass = 'rating-fair';
            }
            ratingBadge = `<span class="rating-badge ${rClass}">★ ${ratingVal.toFixed(1)}</span>`;
        }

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

        let tagsHtml = '';
        if (item.search_region && item.search_region.trim() !== '') {
            const regions = item.search_region.split(/[;]+/).map(r => r.trim()).filter(Boolean);
            if (regions.length > 1) {
                tagsHtml += `<span class="region-tag duplicate" style="background: rgba(100, 116, 139, 0.15); color: #94a3b8; border: 1px solid rgba(100, 116, 139, 0.3);" title="Объект встретился в поисках: ${item.search_region}">🔁 Повтор ×${regions.length}: ${item.search_region}</span> `;
            } else {
                tagsHtml += `<span class="region-tag single" title="Регион поиска">📍 ${item.search_region}</span> `;
            }
        }

        if (item.rating_comment && item.rating_comment.trim() !== '' && !isRejected) {
            const comment = item.rating_comment.trim();
            const isFullGuide = comment.length > 650;
            const isBlitz = comment.startsWith('Блиц-оценка:');
            const isQuickAudit = /(?:суть|вердикт|verdict|essence|quick audit)/i.test(comment);

            if (isBlitz) {
                tagsHtml += `<span style="display: inline-block; background: rgba(20, 184, 166, 0.15); color: #2dd4bf; font-size: 11px; padding: 2px 6px; border-radius: 4px; border: 1px solid rgba(20, 184, 166, 0.3); margin-left: 4px;">⚡ Пройдена блиц-оценка</span>`;
            } else if (isFullGuide) {
                tagsHtml += `<span style="display: inline-block; background: rgba(52, 211, 153, 0.15); color: #34d399; font-size: 11px; padding: 2px 6px; border-radius: 4px; border: 1px solid rgba(52, 211, 153, 0.3); margin-left: 4px;">📖 Есть подробный гайд</span>`;
            } else if (isQuickAudit || comment.length <= 650) {
                tagsHtml += `<span style="display: inline-block; background: rgba(139, 92, 246, 0.15); color: #a78bfa; font-size: 11px; padding: 2px 6px; border-radius: 4px; border: 1px solid rgba(139, 92, 246, 0.3); margin-left: 4px;">⚡ Экспресс-аудит</span>`;
            }
        }

        if (tagsHtml) {
            nameHtml += `<div style="margin-top: 4px;">${tagsHtml}</div>`;
        }

        let statusBadges = '';
        if (isImported) {
            const lists = item.imported_list.split(',').map(l => l.trim()).filter(Boolean);
            const titleText = lists.length > 1 ? `В списках (${lists.length}): ${item.imported_list}` : `В списках: ${item.imported_list}`;
            statusBadges += `<span class="imported-list-tag" style="display: inline-block; margin-right: 6px; margin-top: 3px;" title="Уже добавлен в эти списки Google Maps">📌 ${titleText}</span>`;
        }

        if (isRejected) {
            statusBadges += `<span style="display: inline-block; background: rgba(107, 114, 128, 0.15); color: #9ca3af; font-size: 11px; padding: 2px 6px; border-radius: 4px; margin-right: 6px; margin-top: 3px;">❌ Не интересно</span>`;
        } else if (item.is_queued) {
            statusBadges += `<span style="display: inline-block; background: rgba(59, 130, 246, 0.15); color: #60a5fa; font-size: 11px; padding: 2px 6px; border-radius: 4px; margin-right: 6px; margin-top: 3px;" title="Объект перенесен в очередь импорта на третью вкладку">🚀 Отправлено на импорт</span>`;
        } else if (!isImported) {
            statusBadges += `<span style="display: inline-block; background: rgba(245, 158, 11, 0.25); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.6); font-weight: 600; font-size: 11px; padding: 2px 6px; border-radius: 4px; margin-right: 6px; margin-top: 3px;" title="Объект ожидает вашего решения">⏳ Ожидает решения</span>`;
        }

        if (statusBadges) {
            nameHtml += `<div style="margin-top: 2px;">${statusBadges}</div>`;
        }

        tr.innerHTML = `
            <td>${idx + 1}</td>
            <td>${nameHtml}</td>
            <td>${ratingBadge}</td>
            <td class="col-delete">
                <button class="btn-delete" onclick="deleteEvaluated(${item.id}, '${itemName}'); event.stopPropagation();" title="Удалить">
                    <svg viewBox="0 0 24 24"><path d="M6 19c0 1.1.9 2 2 2h8c1.1 0 2-.9 2-2V7H6v12zM19 4h-3.5l-1-1h-5l-1 1H5v2h14V4z"/></svg>
                </button>
            </td>
        `;
        tbody.appendChild(tr);
    });

    if (!selectedTableItemId && displayItems.length > 0) {
        selectTableItem(displayItems[0].id);
    } else if (selectedPanelItemId) {
        loadPanelItemOnly(selectedPanelItemId);
    }
}

function updatePanelBackButton() {
    const btn = document.getElementById('btnPanelBack');
    if (!btn) return;
    if (panelBackStack.length > 0) {
        const prev = panelBackStack[panelBackStack.length - 1];
        const shortName = prev.name.length > 22 ? prev.name.slice(0, 22) + '…' : prev.name;
        btn.innerText = `← Назад (${shortName})`;
        btn.title = `Вернуться к «${prev.name}»`;
        btn.style.display = 'inline-block';
    } else {
        btn.style.display = 'none';
    }
}

// Выбор строки в таблице слева: обновляет и фокус в таблице, и правую карточку
async function selectTableItem(id) {
    selectedTableItemId = id;
    panelBackStack = [];
    updatePanelBackButton();

    document.querySelectorAll('#evaluatedTableBody tr').forEach(tr => tr.classList.remove('selected-row'));
    const activeRow = document.getElementById(`eval-row-${id}`);
    if (activeRow) activeRow.classList.add('selected-row');

    await loadPanelItemOnly(id);
}

// Загрузка объекта ТОЛЬКО в правую панель (не меняя выделение в таблице слева)
async function loadPanelItemOnly(id) {
    selectedPanelItemId = id;
    toggleEditComment(false);
    toggleEditList(false);

    const res = await fetch(`/api/evaluated/${id}`);
    if (!res.ok) return;
    const item = await res.json();
    currentPanelItemObj = item;

    const panel = document.getElementById('previewPanel');
    panel.style.display = 'flex';
    
    const archiveMark = item.hidden === 1 ? ' [Архив]' : '';
    document.getElementById('panelTitle').innerText = item.name + (item.original_name ? ` (${item.original_name})` : '') + archiveMark;

    document.getElementById('panelTargetListName').innerText = item.list_name || 'Хочу посетить';
    document.getElementById('panelTargetListInput').value = item.list_name || 'Хочу посетить';

    const imgContainer = document.getElementById('panelImageContainer');
    if (item.image) {
        imgContainer.innerHTML = `<img src="${item.image}" style="max-width: 100%; max-height: 100%; border-radius: 4px; object-fit: cover;" onerror="this.parentElement.innerHTML='<span style=\\'color:#6b7280; font-size:12px;\\'>Не удалось загрузить фото</span>'">`;
    } else {
        imgContainer.innerHTML = `<span style="color: #6b7280; font-size: 12px;">Изображение отсутствует</span>`;
    }

    const linksContainer = document.getElementById('panelLinks');
    let linksHtml = '';
    if (item.url) {
        linksHtml += `<a href="${item.url}" target="_blank" style="color: #2d88ff; text-decoration: none; margin-right: 8px;">🔗 Trip.com</a>`;
    }
    if (item.lat && item.lon && item.lat !== 0.0) {
        const mapUrl = `https://www.google.com/maps?q=${item.lat},${item.lon}`;
        linksHtml += `<a href="${mapUrl}" target="_blank" style="color: #10b981; text-decoration: none;" title="${item.lat.toFixed(4)}, ${item.lon.toFixed(4)}">🗺 Карта</a>`;
    }
    linksContainer.innerHTML = linksHtml;

    const ratingVal = parseFloat(item.rating);
    let ratingHtml = `<span style="color: #9ca3af;">Оценка не проводилась</span>`;
    if (!isNaN(ratingVal)) {
        let color = '#f87171';
        if (ratingVal >= 8.0) color = '#4ade80';
        else if (ratingVal >= 6.5) color = '#a3e635';
        else if (ratingVal >= 4.5) color = '#facc15';
        
        ratingHtml = `<strong style="color: ${color};">Рейтинг: ${ratingVal.toFixed(1)}</strong>`;
    }
    document.getElementById('panelRating').innerHTML = ratingHtml;
    
    const commentText = item.rating_comment || '';
    document.getElementById('panelTextContent').innerText = commentText || 'Нажмите «Экспресс-аудит», чтобы оценить перспективность объекта.';
    document.getElementById('panelTextEditArea').value = commentText;

    loadNearbyItems(id);
}

// Переход по соседу: не сдвигает фокус в таблице слева, запоминает историю для кнопки «Назад»
async function openNearbyItem(id) {
    if (currentPanelItemObj && currentPanelItemObj.id !== id) {
        panelBackStack.push({
            id: currentPanelItemObj.id,
            name: currentPanelItemObj.name || `#${currentPanelItemObj.id}`
        });
        updatePanelBackButton();
    }
    await loadPanelItemOnly(id);
}

// Возврат на шаг назад по кнопке «← Назад»
async function goBackPanelItem() {
    if (panelBackStack.length === 0) return;
    const prev = panelBackStack.pop();
    updatePanelBackButton();
    await loadPanelItemOnly(prev.id);
}

async function loadNearbyItems(id) {
    const box = document.getElementById('panelNearbyContainer');
    const listEl = document.getElementById('panelNearbyList');
    if (!box || !listEl) return;

    box.style.display = 'none';
    listEl.innerHTML = '';

    try {
        const res = await fetch(`/api/evaluated/${id}/nearby?radius_km=100&limit=5`);
        if (!res.ok || selectedPanelItemId !== id) return;
        const items = await res.json();

        if (!items.length) return;

        listEl.innerHTML = items.map(n => {
            const distStr = n.distance_km < 1
                ? `${n.distance_m} м`
                : `${n.distance_km.toFixed(1)} км`;

            const rVal = parseFloat(n.rating);
            let rColor = '#6b7280';
            let rText = '—';
            if (!isNaN(rVal) && rVal > 0) {
                rText = `★ ${rVal.toFixed(1)}`;
                if (rVal >= 8.0) rColor = '#4ade80';
                else if (rVal >= 6.5) rColor = '#a3e635';
                else if (rVal >= 4.5) rColor = '#facc15';
                else rColor = '#f87171';
            }

            let badge = '';
            if (n.imported_list) {
                badge = `<span style="color: #60a5fa; font-size: 11px;" title="В списках: ${escapeHtml(n.imported_list)}">✅</span>`;
            } else if (n.is_queued) {
                badge = `<span style="color: #60a5fa; font-size: 11px;" title="Отправлено на импорт">✈️</span>`;
            } else if (n.is_rejected) {
                badge = `<span style="color: #9ca3af; font-size: 11px;" title="Отклонено">❌</span>`;
            } else if (n.hidden === 1) {
                badge = `<span style="color: #9ca3af; font-size: 11px;" title="В архиве">🗄</span>`;
            }

            const fullName = escapeHtml(n.name) + (n.original_name ? ` (${escapeHtml(n.original_name)})` : '');
            const snippetText = n.snippet ? `\n\n${escapeHtml(n.snippet)}` : '';
            const titleAttr = `${fullName}${snippetText}`;

            const clickAttr = `onclick="openNearbyItem(${n.id})" style="cursor: pointer; color: #e4e6eb; text-decoration: underline dotted #6b7280;"`;

            return `
            <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 2px 0; border-bottom: 1px solid #242526;">
                <div style="min-width: 0; flex: 1; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;" title="${titleAttr}">
                    <span style="color: #34d399; font-weight: 600; display: inline-block; min-width: 54px;">${distStr}</span>
                    ${badge}
                    <span ${clickAttr}>${escapeHtml(n.name)}</span>
                </div>
                <span style="color: ${rColor}; font-weight: 600; flex-shrink: 0;">${rText}</span>
            </div>`;
        }).join('');

        box.style.display = 'block';
    } catch (e) {
        console.error('Ошибка загрузки ближайших объектов:', e);
    }
}

async function copyCommentText() {
    const isEditing = document.getElementById('panelTextEditContainer').style.display === 'flex';
    const textToCopy = isEditing
        ? document.getElementById('panelTextEditArea').value
        : (currentPanelItemObj?.rating_comment || document.getElementById('panelTextContent').innerText);

    if (!textToCopy || textToCopy === 'Нажмите «Экспресс-аудит», чтобы оценить перспективность объекта.') {
        return;
    }

    const btn = document.getElementById('btnCopyComment');
    const originalHtml = btn.innerHTML;

    try {
        await navigator.clipboard.writeText(textToCopy);
        btn.innerHTML = '✓ Скопировано';
        btn.style.color = '#4ade80';
        setTimeout(() => {
            btn.innerHTML = originalHtml;
            btn.style.color = '';
        }, 1500);
    } catch (err) {
        const textarea = document.createElement('textarea');
        textarea.value = textToCopy;
        textarea.style.position = 'fixed';
        textarea.style.opacity = '0';
        document.body.appendChild(textarea);
        textarea.select();
        document.execCommand('copy');
        document.body.removeChild(textarea);

        btn.innerHTML = '✓ Скопировано';
        btn.style.color = '#4ade80';
        setTimeout(() => {
            btn.innerHTML = originalHtml;
            btn.style.color = '';
        }, 1500);
    }
}

function toggleEditComment(showEdit) {
    document.getElementById('panelTextViewContainer').style.display = showEdit ? 'none' : 'flex';
    document.getElementById('panelTextEditContainer').style.display = showEdit ? 'flex' : 'none';
    document.getElementById('btnEditComment').style.display = showEdit ? 'none' : 'inline-block';
    if (showEdit) {
        const area = document.getElementById('panelTextEditArea');
        area.value = currentPanelItemObj ? (currentPanelItemObj.rating_comment || '') : '';
        area.focus();
    }
}

async function saveCommentEdit() {
    if (!selectedPanelItemId) return;
    const newText = document.getElementById('panelTextEditArea').value;
    
    const res = await fetch(`/api/evaluated/${selectedPanelItemId}/update`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ rating_comment: newText })
    });
    
    if (res.ok) {
        if (currentPanelItemObj) currentPanelItemObj.rating_comment = newText;
        document.getElementById('panelTextContent').innerText = newText;
        toggleEditComment(false);
        loadEvaluatedData();
    } else {
        alert('Ошибка при сохранении текста');
    }
}

function toggleEditList(showEdit) {
    document.getElementById('targetDisplayRow').style.display = showEdit ? 'none' : 'flex';
    document.getElementById('targetEditRow').style.display = showEdit ? 'block' : 'none';
    if (showEdit) {
        const inp = document.getElementById('panelTargetListInput');
        inp.value = currentPanelItemObj ? (currentPanelItemObj.list_name || 'Хочу посетить') : '';
        inp.focus();
    }
}

async function saveListEdit() {
    if (!selectedPanelItemId) return;
    const newList = document.getElementById('panelTargetListInput').value.trim() || 'Хочу посетить';
    
    const res = await fetch(`/api/evaluated/${selectedPanelItemId}/update`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ list_name: newList })
    });
    
    if (res.ok) {
        if (currentPanelItemObj) currentPanelItemObj.list_name = newList;
        document.getElementById('panelTargetListName').innerText = newList;
        toggleEditList(false);
        loadEvaluatedData();
    } else {
        alert('Ошибка при сохранении списка');
    }
}

async function rateSelectedPanelItem(fullDescription = false) {
    if (!selectedPanelItemId) return;
    toggleEditComment(false);
    
    const resMeta = await fetch(`/api/evaluated/${selectedPanelItemId}`);
    if (!resMeta.ok) return;
    const item = await resMeta.json();

    const sel = document.getElementById('guideModelSelect');
    const selectedModel = sel ? sel.value : '';

    const textDiv = document.getElementById('panelTextContent');
    textDiv.innerText = fullDescription
        ? `🤖 Генерация полного описания (${selectedModel || 'AI'})...`
        : '⚡ Экспресс-аудит объекта (дешево)...';

    try {
        const res = await fetch('/api/ai/rate_place', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ 
                id: item.id,
                name: item.name, 
                original_name: item.original_name || '', 
                address: item.address || '',
                full_description: fullDescription,
                model_name: selectedModel
            })
        });
        const data = await res.json();
        if (res.ok && data.status === 'success') {
            loadPanelItemOnly(selectedPanelItemId);
            loadEvaluatedData();
        } else {
            textDiv.innerText = 'Ошибка при генерации.';
        }
    } catch (e) {
        textDiv.innerText = 'Сбой запроса к серверу.';
    }
}

async function rejectSelectedPanelItem() {
    if (!selectedPanelItemId) return;
    try {
        const res = await fetch(`/api/evaluated/${selectedPanelItemId}/reject`, { method: 'POST' });
        if (res.ok) {
            await loadEvaluatedData();
            await loadPanelItemOnly(selectedPanelItemId);
        } else {
            alert('Ошибка при отклонении объекта.');
        }
    } catch (e) {
        alert('Сбой запроса к серверу.');
    }
}

async function runBlitzRate() {
    const itemIds = evaluatedItems
        .filter(item => {
            const isRejected = item.rating_comment && item.rating_comment.startsWith('Отклонено:');
            const isImported = item.imported_list && item.imported_list.trim() !== '';
            return !isRejected && !isImported && (!item.rating || item.rating === '-');
        })
        .map(item => item.id);

    if (itemIds.length === 0) {
        alert('Нет подходящих неоцененных объектов на экране!');
        return;
    }

    const btn = document.getElementById('btnBlitzRate');
    btn.disabled = true;
    btn.innerText = '⏳ Блиц-оценка запущена в фоне...';

    try {
        const res = await fetch('/api/ai/batch_rate_blitz', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ item_ids: itemIds })
        });
        const data = await res.json();
        if (res.ok && data.status === 'started') {
            const pollInterval = setInterval(async () => {
                try {
                    const stRes = await fetch('/api/ai/blitz_status');
                    const st = await stRes.json();
                    if (st.is_running) {
                        btn.innerText = `⏳ ${st.message || 'Выполняется...'}`;
                        loadEvaluatedData();
                    } else {
                        clearInterval(pollInterval);
                        btn.disabled = false;
                        btn.innerText = '⚡ Блиц-оценка (экран)';
                        loadEvaluatedData();
                    }
                } catch (e) {
                    clearInterval(pollInterval);
                    btn.disabled = false;
                    btn.innerText = '⚡ Блиц-оценка (экран)';
                }
            }, 2500);
        } else {
            alert(data.message || 'Ошибка запуска блица');
            btn.disabled = false;
            btn.innerText = '⚡ Блиц-оценка (экран)';
        }
    } catch (e) {
        alert('Сбой запроса к серверу.');
        btn.disabled = false;
        btn.innerText = '⚡ Блиц-оценка (экран)';
    }
}

async function rateAllItems() {
    if (isBatchRating) {
        isBatchRating = false;
        document.getElementById('btnRateAll').innerText = '⚡ Оценить всё через ИИ (экспресс)';
        return;
    }

    isBatchRating = true;
    const btn = document.getElementById('btnRateAll');
    btn.innerText = '■ Остановить';
    btn.className = 'btn-stop';

    const targetItems = evaluatedItems.filter(item => {
        const isRejected = item.rating_comment && item.rating_comment.startsWith('Отклонено:');
        const isImported = item.imported_list && item.imported_list.trim() !== '';
        return !isRejected && !isImported && (!item.rating || item.rating === '-');
    });

    for (let item of targetItems) {
        if (!isBatchRating) break;
        selectTableItem(item.id);
        await rateSelectedPanelItem(false);
        await new Promise(r => setTimeout(r, 600));
    }

    isBatchRating = false;
    btn.innerText = '⚡ Оценить всё через ИИ (экспресс)';
    btn.className = 'btn-ai';
}

async function deleteEvaluated(id, name) {
    await fetch(`/api/evaluated/${id}`, { method: 'DELETE' });
    if (selectedTableItemId === id) {
        selectedTableItemId = null;
    }
    await loadEvaluatedData();
}

async function transferCurrentPanelItem() {
    if (!selectedPanelItemId) return;
    const resMeta = await fetch(`/api/evaluated/${selectedPanelItemId}`);
    if (!resMeta.ok) return;
    const item = await resMeta.json();

    const res = await fetch('/api/evaluated/transfer_to_places', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify([item])
    });
    const data = await res.json();
    if (res.ok) {
        if (data.added_count > 0) {
            showModal({
                title: "Успешно",
                body: `Объект «${item.name}» успешно передан в очередь импорта карт!`,
                confirmText: "Хорошо",
                confirmClass: "btn-modal-success",
                singleButton: true,
                onConfirm: () => {}
            });
        } else {
            showModal({
                title: "Уже в очереди",
                body: `Объект «${item.name}» уже присутствует в очереди импорта для этого списка.`,
                confirmText: "Понятно",
                confirmClass: "btn-modal-primary",
                singleButton: true,
                onConfirm: () => {}
            });
        }
        loadEvaluatedData();
        if (typeof loadPlacesData === 'function') {
            loadPlacesData(true);
        }
    }
}

async function repairMissingTripItems() {
    const btn = document.getElementById('btnRepairTrip');
    if (btn) {
        btn.disabled = true;
        btn.innerText = '⏳ Запуск дозагрузки...';
    }

    try {
        const res = await fetch('/api/evaluated/repair_trip', { method: 'POST' });
        const data = await res.json();

        if (!res.ok || data.status !== 'started') {
            alert(data.message || 'Нет объектов для дозагрузки');
            if (btn) {
                btn.disabled = false;
                btn.innerText = '🔧 Дозагрузить пустые (Trip)';
            }
            return;
        }

        const scraperTabBtn = document.getElementById('tabBtnScraper');
        if (scraperTabBtn) switchTab('scraperTab', scraperTabBtn);

        const statusDiv = document.getElementById('scraperStatus');
        const logDiv = document.getElementById('scraperLog');
        const btnStop = document.getElementById('btnStopScraper');

        if (btnStop) btnStop.disabled = false;
        if (statusDiv) {
            statusDiv.style.display = 'block';
            statusDiv.className = 'status-message info';
            statusDiv.textContent = data.message;
        }
        if (logDiv) {
            logDiv.style.display = 'block';
            logDiv.textContent = 'Запуск дозагрузки координат...';
        }

        const pollInterval = setInterval(async () => {
            try {
                const logRes = await fetch('/api/scraper/logs');
                const logData = await logRes.json();
                if (logDiv) {
                    logDiv.textContent = logData.logs;
                    logDiv.scrollTop = logDiv.scrollHeight;
                }

                if (
                    logData.logs.includes('Дозагрузка завершена') ||
                    logData.logs.includes('Дозагрузка остановлена') ||
                    logData.logs.includes('[ERROR]')
                ) {
                    clearInterval(pollInterval);
                    if (btnStop) btnStop.disabled = true;
                    if (btn) {
                        btn.disabled = false;
                        btn.innerText = '🔧 Дозагрузить пустые (Trip)';
                    }
                    if (statusDiv) {
                        statusDiv.className = 'status-message success';
                        statusDiv.textContent = 'Дозагрузка завершена! Обновляем список...';
                    }
                    await loadEvaluatedData();
                    const evalTabBtn = document.getElementById('tabBtnEvaluate');
                    if (evalTabBtn) switchTab('evaluateTab', evalTabBtn);
                }
            } catch (e) {}
        }, 1500);

    } catch (e) {
        alert('Ошибка сети при запуске дозагрузки.');
        if (btn) {
            btn.disabled = false;
            btn.innerText = '🔧 Дозагрузить пустые (Trip)';
        }
    }
}

// --- Управление калибровочными эталонами оценки ---

let anchorsGroupMode = 'score'; // 'score' | 'category'
const expandedAnchorIds = new Set();
const collapsedAnchorGroups = new Set();

function updateAnchorCategoryDatalist(anchors) {
    const datalist = document.getElementById('anchorCategoryOptions');
    if (!datalist) return;

    const uniqueCategories = Array.from(
        new Set(
            (anchors || [])
                .map(a => (a.category || '').trim())
                .filter(Boolean)
        )
    ).sort((a, b) => a.localeCompare(b, 'ru'));

    datalist.innerHTML = uniqueCategories
        .map(cat => `<option value="${escapeHtml(cat)}"></option>`)
        .join('');
}

async function refreshAnchorsCount() {
    try {
        const res = await fetch('/api/anchors');
        if (!res.ok) return;
        const list = await res.json();
        updateAnchorCategoryDatalist(list);
        const activeCount = list.filter(x => x.is_active).length;
        const badge = document.getElementById('anchorsCountBadge');
        if (badge) badge.innerText = `${activeCount}/${list.length}`;
    } catch (e) {}
}

function openAddAnchorModal() {
    if (!currentPanelItemObj) return;
    const item = currentPanelItemObj;

    document.getElementById('anchorNameInput').value = item.name || '';
    document.getElementById('anchorLocationInput').value = item.osm_location || item.search_region || item.address || '';
    document.getElementById('anchorCategoryInput').value = '';
    const parsedScore = parseFloat(item.rating);
    document.getElementById('anchorScoreInput').value = !isNaN(parsedScore) ? parsedScore.toFixed(1) : '7.0';

    const rawComment = item.rating_comment || '';
    const auditSplit = rawComment.split(/={3,}\s*AUDIT\s*={3,}/i);
    let draftRationale = '';

    if (auditSplit.length > 1) {
        draftRationale = auditSplit[1]
            .split('\n')
            .filter(line => {
                const l = line.trim();
                if (!l) return false;
                if (/^[-*•]?\s*(TITLE_ORIG|TITLE_TRANSLIT|TITLE_RU|ANCHOR_MATCH|Audit|SCORE|VERDICT)\s*:/i.test(l)) return false;
                if (/^[\d.\s+\-]+$/.test(l)) return false;
                return true;
            })
            .join('\n')
            .trim();
    } else {
        draftRationale = rawComment
            .replace(/^Блиц-оценка:\s*/i, '')
            .replace(/Личный рейтинг:.*$/im, '')
            .trim();
    }

    document.getElementById('anchorRationaleInput').value = draftRationale;
    document.getElementById('addAnchorModal').style.display = 'flex';
}

function closeAddAnchorModal() {
    document.getElementById('addAnchorModal').style.display = 'none';
}

async function submitNewAnchor() {
    const payload = {
        name: document.getElementById('anchorNameInput').value.trim(),
        original_name: currentPanelItemObj ? (currentPanelItemObj.original_name || '') : '',
        location: document.getElementById('anchorLocationInput').value.trim(),
        category: document.getElementById('anchorCategoryInput').value.trim(),
        target_score: parseFloat(document.getElementById('anchorScoreInput').value),
        rationale: document.getElementById('anchorRationaleInput').value.trim(),
    };

    const res = await fetch('/api/anchors', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
    });

    if (res.ok) {
        closeAddAnchorModal();
        refreshAnchorsCount();
        showModal({
            title: 'Эталон сохранён',
            body: `Объект «${payload.name}» с целевой оценкой ${payload.target_score.toFixed(1)} добавлен в калибровку.`,
            confirmText: 'Отлично',
            confirmClass: 'btn-modal-success',
            singleButton: true,
            onConfirm: () => {},
        });
    } else {
        const err = await res.json();
        alert(err.message || 'Ошибка сохранения эталона');
    }
}

function setAnchorsGroupMode(mode) {
    anchorsGroupMode = mode;
    const btnScore = document.getElementById('btnGroupByScore');
    const btnCat = document.getElementById('btnGroupByCategory');
    if (btnScore && btnCat) {
        btnScore.style.background = mode === 'score' ? '#3b82f6' : 'transparent';
        btnScore.style.color = mode === 'score' ? '#fff' : '#b0b3b8';
        btnCat.style.background = mode === 'category' ? '#3b82f6' : 'transparent';
        btnCat.style.color = mode === 'category' ? '#fff' : '#b0b3b8';
    }
    renderAnchorsManagerList();
}

function toggleAnchorGroup(groupStateKey) {
    if (collapsedAnchorGroups.has(groupStateKey)) {
        collapsedAnchorGroups.delete(groupStateKey);
    } else {
        collapsedAnchorGroups.add(groupStateKey);
    }
    renderAnchorsManagerList();
}

function toggleAnchorRationale(id) {
    const box = document.getElementById(`anchor-rationale-box-${id}`);
    const btn = document.getElementById(`anchor-toggle-btn-${id}`);
    if (!box) return;

    const isHidden = box.style.display === 'none';
    box.style.display = isHidden ? 'block' : 'none';
    if (isHidden) {
        expandedAnchorIds.add(id);
        if (btn) btn.innerText = '▴ Свернуть';
    } else {
        expandedAnchorIds.delete(id);
        if (btn) btn.innerText = '▾ Текст';
    }
}

function _getScoreBucket(score) {
    if (score >= 9.0) return { key: '9.0+', title: '🏆 9.0+ — Шедевры (World Must See)', order: 1, color: '#4ade80' };
    if (score >= 8.0) return { key: '8.0-8.9', title: '🌟 8.0–8.9 — Сильные региональные хиты', order: 2, color: '#a3e635' };
    if (score >= 6.5) return { key: '6.5-7.9', title: '👍 6.5–7.9 — Крепкие остановки по маршруту', order: 3, color: '#38bdf8' };
    if (score >= 5.0) return { key: '5.0-6.4', title: '⚖️ 5.0–6.4 — Средние / спорные / новоделы', order: 4, color: '#fbbf24' };
    return { key: '<5.0', title: '🚫 Ниже 5.0 — Проходные / отсев', order: 5, color: '#f87171' };
}

function _getFirstRationaleLine(rationale) {
    const lines = (rationale || '').split('\n').map(l => l.trim()).filter(Boolean);
    if (!lines.length) return 'Без описания';
    if (/^[-*•]?\s*Base\s*:?\s*$/i.test(lines[0]) && lines.length > 1) {
        return lines[1].replace(/^[-*•]\s*/, '');
    }
    return lines[0].replace(/^[-*•]\s*/, '');
}

async function openAnchorsManagerModal() {
    document.getElementById('anchorsManagerModal').style.display = 'flex';
    await renderAnchorsManagerList();
}

function closeAnchorsManagerModal() {
    document.getElementById('anchorsManagerModal').style.display = 'none';
}

async function renderAnchorsManagerList() {
    const container = document.getElementById('anchorsListContainer');
    container.innerHTML = '<div style="color: #9ca3af; padding: 15px;">Загрузка...</div>';

    const res = await fetch('/api/anchors');
    const anchors = await res.json();
    updateAnchorCategoryDatalist(anchors);

    if (!anchors.length) {
        container.innerHTML = '<div style="color: #9ca3af; padding: 20px; text-align: center;">Эталонов пока нет. Откройте любой объект и нажмите «⚖️ В эталоны».</div>';
        return;
    }

    const groupsMap = new Map();
    anchors.forEach(a => {
        const score = Number(a.target_score) || 0;
        if (anchorsGroupMode === 'score') {
            const bucket = _getScoreBucket(score);
            const stateKey = `score:${bucket.key}`;
            if (!groupsMap.has(stateKey)) {
                groupsMap.set(stateKey, { stateKey, title: bucket.title, order: bucket.order, color: bucket.color, items: [] });
            }
            groupsMap.get(stateKey).items.push(a);
        } else {
            const catRaw = (a.category || '').trim();
            const stateKey = `cat:${catRaw ? catRaw.toLowerCase() : '__none__'}`;
            const catTitle = catRaw ? `🏷 ${catRaw}` : '📂 Без категории';
            if (!groupsMap.has(stateKey)) {
                groupsMap.set(stateKey, { stateKey, title: catTitle, order: catRaw ? 1 : 99, color: '#a5b4fc', items: [] });
            }
            groupsMap.get(stateKey).items.push(a);
        }
    });

    const sortedGroups = Array.from(groupsMap.values()).sort((g1, g2) => {
        if (g1.order !== g2.order) return g1.order - g2.order;
        return g1.title.localeCompare(g2.title, 'ru');
    });

    container.innerHTML = sortedGroups.map(group => {
        const isCollapsed = collapsedAnchorGroups.has(group.stateKey);
        const safeStateKey = group.stateKey.replace(/'/g, "\\'");

        const itemsHtml = isCollapsed ? '' : group.items.map(a => {
            const isExpanded = expandedAnchorIds.has(a.id);
            const previewLine = _getFirstRationaleLine(a.rationale)
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;');
            const safeCategory = (a.category || '').replace(/"/g, '&quot;');

            return `
            <div style="background: #18191a; border: 1px solid ${a.is_active ? '#393a3b' : '#262728'}; border-radius: 6px; padding: 8px 12px; opacity: ${a.is_active ? '1' : '0.48'};">
                <div style="display: flex; justify-content: space-between; align-items: center; gap: 10px;">
                    <div style="min-width: 0; flex: 1;">
                        <div style="display: flex; align-items: baseline; gap: 6px; flex-wrap: wrap;">
                            <strong style="color: #fff; font-size: 13px;">${a.name}</strong>
                            ${a.original_name ? `<span style="color: #9ca3af; font-size: 12px;">(${a.original_name})</span>` : ''}
                            ${a.location ? `<span style="color: #60a5fa; font-size: 11px;">· ${a.location}</span>` : ''}
                        </div>
                        <div style="color: #9ca3af; font-size: 12px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; margin-top: 2px;" title="${previewLine}">
                            ${previewLine}
                        </div>
                    </div>

                    <div style="display: flex; align-items: center; gap: 6px; flex-shrink: 0;">
                        <input type="text" value="${safeCategory}" placeholder="Тип..."
                            onchange="updateAnchorField(${a.id}, { category: this.value })"
                            title="Категория (тип) объекта"
                            class="edit-input-field" style="width: 110px; font-size: 11px; padding: 4px 6px; color: #c7d2fe;">
                        <button id="anchor-toggle-btn-${a.id}" onclick="toggleAnchorRationale(${a.id})"
                            style="background: #2c2d2e; color: #d4d4d4; font-size: 11px; padding: 4px 8px; border-radius: 4px; border: 1px solid #3f4042;">
                            ${isExpanded ? '▴ Свернуть' : '▾ Текст'}
                        </button>
                        <label style="font-size: 11px; color: #9ca3af; cursor: pointer; display: flex; align-items: center; gap: 3px;" title="Участвует в калибровке">
                            <input type="checkbox" ${a.is_active ? 'checked' : ''} onchange="toggleAnchorActive(${a.id}, this.checked)"> Вкл
                        </label>
                        <input type="number" step="0.1" min="1" max="10" value="${Number(a.target_score).toFixed(1)}"
                            onchange="updateAnchorField(${a.id}, { target_score: parseFloat(this.value) })"
                            class="edit-input-field" style="width: 56px; font-weight: bold; color: #fbbf24; text-align: center; padding: 4px;">
                        <button class="btn-delete" onclick="deleteAnchorItem(${a.id})" title="Удалить эталон" style="padding: 4px 6px;">🗑</button>
                    </div>
                </div>

                <div id="anchor-rationale-box-${a.id}" style="display: ${isExpanded ? 'block' : 'none'}; margin-top: 8px;">
                    <textarea onchange="updateAnchorField(${a.id}, { rationale: this.value })"
                        class="edit-input-field" style="width: 100%; height: 96px; box-sizing: border-box; font-size: 12px; line-height: 1.4;">${a.rationale}</textarea>
                </div>
            </div>`;
        }).join('');

        return `
        <div style="background: #202122; border: 1px solid #323334; border-radius: 8px; padding: 10px;">
            <div onclick="toggleAnchorGroup('${safeStateKey}')"
                style="display: flex; justify-content: space-between; align-items: center; cursor: pointer; user-select: none; ${isCollapsed ? '' : 'margin-bottom: 8px; padding-bottom: 6px; border-bottom: 1px solid #323334;'}">
                <span style="font-weight: 600; font-size: 13px; color: ${group.color};">
                    <span style="display: inline-block; width: 14px; color: #9ca3af;">${isCollapsed ? '▸' : '▾'}</span>${group.title}
                </span>
                <span style="font-size: 11px; color: #9ca3af; background: #18191a; padding: 2px 8px; border-radius: 10px;">${group.items.length} шт.</span>
            </div>
            ${isCollapsed ? '' : `<div style="display: flex; flex-direction: column; gap: 6px;">${itemsHtml}</div>`}
        </div>`;
    }).join('');
}

async function toggleAnchorActive(id, isActive) {
    await updateAnchorField(id, { is_active: isActive });
    await renderAnchorsManagerList();
}

async function updateAnchorField(id, patch) {
    await fetch(`/api/anchors/${id}/update`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
    });
    refreshAnchorsCount();
    if ('target_score' in patch || 'category' in patch) {
        await renderAnchorsManagerList();
    }
}

async function deleteAnchorItem(id) {
    expandedAnchorIds.delete(id);
    await fetch(`/api/anchors/${id}`, { method: 'DELETE' });
    refreshAnchorsCount();
    await renderAnchorsManagerList();
}