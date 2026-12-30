let evaluatedItems = [];
let selectedTableItemId = null;   // Выделенная строка в таблице слева
let selectedPanelItemId = null;   // Объект, открытый в правой карточке
let currentPanelItemObj = null;
let currentPanelPhotos = [];
let currentPanelPhotoIdx = 0;
let fetchingPhotoIds = new Set();
let lightboxPhotos = [];
let lightboxIdx = 0;
let lightboxItemId = null;
let lightboxOnUpdated = null;
let panelBackStack = [];          // История переходов по соседним объектам [{ id, name }]
let isBatchRating = false;

let currentCardController = null;
let currentNearbyController = null;
let currentPhotosController = null;

const SEARCH_MODEL_STORAGE_KEY = 'selected_search_model';
const SCORE_MODEL_STORAGE_KEY = 'selected_score_model';
const GUIDE_MODEL_STORAGE_KEY = 'selected_guide_model';
const MEDIAN_RUNS_STORAGE_KEY = 'selected_median_runs';
const VISUAL_OBS_ENABLED_STORAGE_KEY = 'visual_obs_enabled';
const VISUAL_OBS_MODEL_STORAGE_KEY = 'visual_obs_model';
const VISUAL_OBS_LAST_SETTINGS_KEY = 'visual_obs_last_settings_model';
const VISUAL_OBS_USER_OVERRIDE_KEY = 'visual_obs_user_override';

function _populateModelSelect(sel, items, preferredId) {
    if (!sel || !items || !items.length) return;
    const validPreferred = items.some(m => m.id === preferredId) ? preferredId : items[0].id;
    sel.innerHTML = items.map(m =>
        `<option value="${m.id}" ${m.id === validPreferred ? 'selected' : ''}>${m.label}</option>`
    ).join('');
}

function resetMedianRunsToDefault() {
    const runsSel = document.getElementById('medianRunsSelect');
    if (!runsSel) return;
    const hasAuto = [...runsSel.options].some(o => o.value === 'auto');
    runsSel.value = hasAuto ? 'auto' : '5';
}

function syncVisualObsSelectVisibility() {
    const cb = document.getElementById('visualObsEnabled');
    const sel = document.getElementById('visualObsModelSelect');
    if (!cb || !sel) return;
    sel.style.display = cb.checked ? '' : 'none';
}

function onVisualObsChange() {
    const cb = document.getElementById('visualObsEnabled');
    const sel = document.getElementById('visualObsModelSelect');
    if (cb) {
        localStorage.setItem(VISUAL_OBS_ENABLED_STORAGE_KEY, cb.checked ? '1' : '0');
    }
    if (sel && sel.value) {
        localStorage.setItem(VISUAL_OBS_MODEL_STORAGE_KEY, sel.value);
        localStorage.setItem(VISUAL_OBS_USER_OVERRIDE_KEY, '1');
    }
    syncVisualObsSelectVisibility();
    saveSelectedGuideModel();
}

function _initVisualObsControls(models, defaultModelFromSettings = '') {
    const cb = document.getElementById('visualObsEnabled');
    const sel = document.getElementById('visualObsModelSelect');
    if (!cb || !sel) return;

    const savedEnabled = localStorage.getItem(VISUAL_OBS_ENABLED_STORAGE_KEY) === '1';
    const savedModel = (localStorage.getItem(VISUAL_OBS_MODEL_STORAGE_KEY) || '').trim();
    const lastSettingsModel = (localStorage.getItem(VISUAL_OBS_LAST_SETTINGS_KEY) || '').trim();
    const userOverride = localStorage.getItem(VISUAL_OBS_USER_OVERRIDE_KEY) === '1';
    const settingsModel = (defaultModelFromSettings || '').trim();

    if (Array.isArray(models) && models.length > 0) {
        sel.innerHTML = models
            .filter(m => m && m.id)
            .map(m => `<option value="${m.id}">${m.label || m.id}</option>`)
            .join('');
    }

    let targetModel = '';
    if (settingsModel && settingsModel !== lastSettingsModel) {
        // В Настройках выбрали новую модель по умолчанию — синхронизируемся с ней
        targetModel = settingsModel;
        localStorage.setItem(VISUAL_OBS_MODEL_STORAGE_KEY, settingsModel);
        localStorage.setItem(VISUAL_OBS_USER_OVERRIDE_KEY, '0');
    } else if (settingsModel && !userOverride) {
        targetModel = settingsModel;
        localStorage.setItem(VISUAL_OBS_MODEL_STORAGE_KEY, settingsModel);
    } else {
        targetModel = savedModel || settingsModel;
    }

    if (settingsModel) {
        localStorage.setItem(VISUAL_OBS_LAST_SETTINGS_KEY, settingsModel);
    }

    cb.checked = savedEnabled;
    if (targetModel && [...sel.options].some(o => o.value === targetModel)) {
        sel.value = targetModel;
    } else if (settingsModel && [...sel.options].some(o => o.value === settingsModel)) {
        sel.value = settingsModel;
    }
    syncVisualObsSelectVisibility();
}

async function initGuideModelSelector() {
    const searchSel = document.getElementById('searchModelSelect');
    const scoreSel = document.getElementById('scoreModelSelect');
    const guideSel = document.getElementById('guideModelSelect');
    const runsSel = document.getElementById('medianRunsSelect');
    if (!searchSel && !scoreSel && !guideSel && !runsSel) return;

    try {
        const res = await fetch('/api/ai/models');
        if (!res.ok) return;
        const data = await res.json();
        const models = data.models || [];
        const searchModels = data.search_models || [];

        const savedSearch = localStorage.getItem(SEARCH_MODEL_STORAGE_KEY) || data.default_search || 'none';
        const savedScore = localStorage.getItem(SCORE_MODEL_STORAGE_KEY) || data.default_score || data.default || '';
        const savedGuide = localStorage.getItem(GUIDE_MODEL_STORAGE_KEY) || data.default_guide || data.default || '';

        _populateModelSelect(searchSel, searchModels, savedSearch);
        _populateModelSelect(scoreSel, models, savedScore);
        _populateModelSelect(guideSel, models, savedGuide);
        _initVisualObsControls(data.all_models || models, data.default_visual_obs_model || '');

        resetMedianRunsToDefault();
        if (runsSel) {
            localStorage.setItem(MEDIAN_RUNS_STORAGE_KEY, 'auto');
        }
    } catch (e) {
        console.error('Ошибка загрузки списка моделей:', e);
    }
}

function saveSelectedGuideModel() {
    const searchSel = document.getElementById('searchModelSelect');
    const scoreSel = document.getElementById('scoreModelSelect');
    const guideSel = document.getElementById('guideModelSelect');
    const obsCb = document.getElementById('visualObsEnabled');
    const obsSel = document.getElementById('visualObsModelSelect');

    if (searchSel && searchSel.value) {
        localStorage.setItem(SEARCH_MODEL_STORAGE_KEY, searchSel.value);
    }
    if (scoreSel && scoreSel.value) {
        localStorage.setItem(SCORE_MODEL_STORAGE_KEY, scoreSel.value);
    }
    if (guideSel && guideSel.value) {
        localStorage.setItem(GUIDE_MODEL_STORAGE_KEY, guideSel.value);
    }
    if (obsCb) {
        localStorage.setItem(VISUAL_OBS_ENABLED_STORAGE_KEY, obsCb.checked ? '1' : '0');
    }
    if (obsSel && obsSel.value) {
        localStorage.setItem(VISUAL_OBS_MODEL_STORAGE_KEY, obsSel.value);
    }
}

document.addEventListener('DOMContentLoaded', () => {
    _initVisualObsControls([]);
    initGuideModelSelector();
});

document.addEventListener('keydown', (e) => {
    const lbModal = document.getElementById('photoLightboxModal');
    if (lbModal && lbModal.style.display === 'flex') {
        if (e.key === 'Escape') closePhotoLightbox();
        else if (e.key === 'ArrowLeft') stepLightboxPhoto(-1);
        else if (e.key === 'ArrowRight') stepLightboxPhoto(1);
        return;
    }
    if (e.key === 'Escape') {
        const modal = document.getElementById('scoreLogModal');
        if (modal && modal.style.display === 'flex') {
            closeScoreLogModal();
        }
    }
});

function openPhotoLightbox(photos, idx = 0, itemId = null, onUpdated = null) {
    if (!photos || !photos.length) return;
    lightboxPhotos = [...photos];
    lightboxIdx = ((idx % lightboxPhotos.length) + lightboxPhotos.length) % lightboxPhotos.length;
    lightboxItemId = itemId;
    lightboxOnUpdated = typeof onUpdated === 'function' ? onUpdated : null;

    const delBtn = document.getElementById('btnDeleteLightboxPhoto');
    if (delBtn) {
        delBtn.style.display = lightboxItemId ? 'inline-block' : 'none';
        delBtn.disabled = false;
    }

    const modal = document.getElementById('photoLightboxModal');
    if (!modal) return;
    renderLightboxPhoto();
    modal.style.display = 'flex';
}

function renderLightboxPhoto() {
    const img = document.getElementById('photoLightboxImg');
    const cap = document.getElementById('photoLightboxCaption');
    if (!lightboxPhotos.length) {
        closePhotoLightbox();
        return;
    }
    lightboxIdx = ((lightboxIdx % lightboxPhotos.length) + lightboxPhotos.length) % lightboxPhotos.length;
    if (img) img.src = lightboxPhotos[lightboxIdx];
    if (cap) cap.innerText = `Фото ${lightboxIdx + 1} из ${lightboxPhotos.length}`;
}

function stepLightboxPhoto(delta) {
    if (!lightboxPhotos.length) return;
    lightboxIdx = ((lightboxIdx + delta) % lightboxPhotos.length + lightboxPhotos.length) % lightboxPhotos.length;
    renderLightboxPhoto();
}

async function deleteLightboxPhoto() {
    if (!lightboxItemId || !lightboxPhotos.length) return;
    const targetUrl = lightboxPhotos[lightboxIdx];
    const delBtn = document.getElementById('btnDeleteLightboxPhoto');
    if (delBtn) delBtn.disabled = true;

    try {
        const res = await fetch(`/api/evaluated/${lightboxItemId}/delete_photo`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ image: targetUrl }),
        });
        if (!res.ok) {
            alert('Не удалось удалить фото из галереи.');
            return;
        }
        const data = await res.json();
        const nextPhotos = Array.isArray(data.images)
            ? data.images
            : lightboxPhotos.filter(u => u !== targetUrl);
        const nextCover = data.image !== undefined ? data.image : (nextPhotos[0] || '');

        lightboxPhotos = nextPhotos;
        if (lightboxIdx >= lightboxPhotos.length) {
            lightboxIdx = Math.max(0, lightboxPhotos.length - 1);
        }

        const cachedItem = evaluatedItems.find(it => it.id === lightboxItemId);
        if (cachedItem) {
            cachedItem.images = nextPhotos;
            cachedItem.image = nextCover;
        }

        if (selectedPanelItemId === lightboxItemId) {
            currentPanelPhotos = [...nextPhotos];
            if (currentPanelPhotoIdx >= currentPanelPhotos.length) {
                currentPanelPhotoIdx = Math.max(0, currentPanelPhotos.length - 1);
            }
            if (currentPanelItemObj) {
                currentPanelItemObj.images = currentPanelPhotos;
                currentPanelItemObj.image = nextCover;
            }
            renderPanelGallery();
        }

        if (lightboxOnUpdated) {
            lightboxOnUpdated(nextPhotos, nextCover);
        }

        if (!lightboxPhotos.length) {
            closePhotoLightbox();
        } else {
            renderLightboxPhoto();
        }
    } catch (e) {
        console.error('Ошибка удаления фото:', e);
        alert('Сбой запроса при удалении фото.');
    } finally {
        if (delBtn && document.getElementById('photoLightboxModal')?.style.display === 'flex') {
            delBtn.disabled = false;
        }
    }
}

function closePhotoLightbox() {
    const modal = document.getElementById('photoLightboxModal');
    if (modal) modal.style.display = 'none';
    lightboxPhotos = [];
    lightboxIdx = 0;
    lightboxItemId = null;
    lightboxOnUpdated = null;
}

function renderPanelGallery() {
    const imgContainer = document.getElementById('panelImageContainer');
    const counterEl = document.getElementById('panelPhotoCounter');
    const coverBtn = document.getElementById('btnSetCoverPhoto');
    if (!imgContainer) return;

    if (!currentPanelPhotos.length) {
        imgContainer.innerHTML = `<span style="color: #6b7280; font-size: 12px;">Изображение отсутствует</span>`;
        if (counterEl) counterEl.innerText = '';
        if (coverBtn) coverBtn.style.display = 'none';
        return;
    }

    currentPanelPhotoIdx = ((currentPanelPhotoIdx % currentPanelPhotos.length) + currentPanelPhotos.length) % currentPanelPhotos.length;
    const currentUrl = currentPanelPhotos[currentPanelPhotoIdx];
    const hasMany = currentPanelPhotos.length > 1;
    const itemIdForLightbox = currentPanelItemObj?.id || selectedPanelItemId;

    const existingImg = imgContainer.querySelector('img[data-gallery-img]');
    const sameSlideDisplayed = existingImg && existingImg.getAttribute('src') === currentUrl;

    if (!sameSlideDisplayed) {
        imgContainer.innerHTML = `
            <img data-gallery-img="1" src="${currentUrl}" onclick="openPhotoLightbox(currentPanelPhotos, currentPanelPhotoIdx, ${itemIdForLightbox})" title="Нажмите для увеличения" style="max-width: 100%; max-height: 100%; border-radius: 4px; object-fit: cover; cursor: zoom-in;" onerror="this.parentElement.innerHTML='<span style=\\'color:#6b7280; font-size:12px;\\'>Не удалось загрузить фото</span>'">
        `;
    }

    const hasNav = Boolean(imgContainer.querySelector('[data-gallery-nav]'));
    if (hasMany && !hasNav) {
        imgContainer.insertAdjacentHTML('beforeend', `
            <button data-gallery-nav="1" onclick="stepPanelPhoto(-1); event.stopPropagation();" style="position: absolute; left: 6px; top: 50%; transform: translateY(-50%); background: rgba(17,24,39,0.78); color: #fff; border: 1px solid rgba(255,255,255,0.2); border-radius: 50%; width: 26px; height: 26px; font-size: 15px; line-height: 1; cursor: pointer; padding: 0;">‹</button>
            <button data-gallery-nav="1" onclick="stepPanelPhoto(1); event.stopPropagation();" style="position: absolute; right: 6px; top: 50%; transform: translateY(-50%); background: rgba(17,24,39,0.78); color: #fff; border: 1px solid rgba(255,255,255,0.2); border-radius: 50%; width: 26px; height: 26px; font-size: 15px; line-height: 1; cursor: pointer; padding: 0;">›</button>
        `);
    } else if (!hasMany && hasNav) {
        imgContainer.querySelectorAll('[data-gallery-nav]').forEach(el => el.remove());
    }

    if (counterEl) {
        counterEl.innerText = hasMany ? `Фото ${currentPanelPhotoIdx + 1} / ${currentPanelPhotos.length}` : '1 фото';
    }
    if (coverBtn) {
        const isAlreadyCover = currentPanelItemObj && currentPanelItemObj.image === currentUrl;
        coverBtn.style.display = (hasMany && !isAlreadyCover) ? 'inline-block' : 'none';
    }
}

function stepPanelPhoto(delta) {
    if (!currentPanelPhotos.length) return;
    currentPanelPhotoIdx += delta;
    renderPanelGallery();
}

function updateFetchPhotosButtonState(itemId) {
    const btn = document.getElementById('btnFetchMorePhotos');
    if (!btn) return;
    const isLoading = fetchingPhotoIds.has(itemId);
    btn.disabled = isLoading;
    btn.innerText = isLoading ? '⏳ Загрузка...' : '🖼 Ещё фото';
}

async function fetchMorePanelPhotos(mode = 'full') {
    if (!selectedPanelItemId) return;
    const targetId = selectedPanelItemId;
    if (fetchingPhotoIds.has(targetId)) return;

    if (currentPhotosController) currentPhotosController.abort();
    currentPhotosController = new AbortController();

    fetchingPhotoIds.add(targetId);
    updateFetchPhotosButtonState(targetId);

    let switchedToFirstNew = false;

    try {
        const res = await fetch(`/api/evaluated/${targetId}/fetch_photos`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ mode }),
            signal: currentPhotosController.signal,
        });

        if (!res.ok || !res.body) return;

        const reader = res.body.getReader();
        const decoder = new TextDecoder('utf-8');
        let buffer = '';

        while (true) {
            const { value, done } = await reader.read();
            if (done) break;

            buffer += decoder.decode(value, { stream: true });
            const chunks = buffer.split('\n\n');
            buffer = chunks.pop() || '';

            for (const chunk of chunks) {
                const line = chunk.split('\n').find(l => l.startsWith('data: '));
                if (!line) continue;

                let evt;
                try {
                    evt = JSON.parse(line.slice(6));
                } catch (e) {
                    continue;
                }

                if (selectedPanelItemId !== targetId) continue;

                if (evt.type === 'init' || evt.type === 'photo' || evt.type === 'done') {
                    const prevLen = currentPanelPhotos.length;
                    currentPanelPhotos = evt.images || [];
                    if (currentPanelItemObj) {
                        currentPanelItemObj.images = currentPanelPhotos;
                        currentPanelItemObj.image = evt.image || currentPanelItemObj.image;
                    }

                    if (evt.type === 'photo' && !switchedToFirstNew && currentPanelPhotos.length > prevLen) {
                        switchedToFirstNew = true;
                        currentPanelPhotoIdx = currentPanelPhotos.length - 1;
                    }

                    renderPanelGallery();
                }
            }
        }
    } catch (e) {
        if (e.name === 'AbortError') return;
        console.error('Ошибка потоковой загрузки галереи:', e);
    } finally {
        fetchingPhotoIds.delete(targetId);
        if (selectedPanelItemId === targetId) {
            updateFetchPhotosButtonState(targetId);
        }
    }
}

async function setCurrentPhotoAsCover() {
    if (!selectedPanelItemId || !currentPanelPhotos.length) return;
    const coverUrl = currentPanelPhotos[currentPanelPhotoIdx];
    const res = await fetch(`/api/evaluated/${selectedPanelItemId}/set_cover`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ image: coverUrl }),
    });
    if (res.ok) {
        const data = await res.json();
        currentPanelPhotos = data.images || currentPanelPhotos;
        currentPanelPhotoIdx = 0;
        if (currentPanelItemObj) {
            currentPanelItemObj.image = data.image;
            currentPanelItemObj.images = currentPanelPhotos;
        }
        renderPanelGallery();
    }
}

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
            const isFullGuide = comment.length > 1000;
            const isBlitz = comment.startsWith('Блиц-оценка:');
            const isQuickAudit = /(?:суть|вердикт|verdict|essence|quick audit)/i.test(comment);

            if (isBlitz) {
                tagsHtml += `<span style="display: inline-block; background: rgba(20, 184, 166, 0.15); color: #2dd4bf; font-size: 11px; padding: 2px 6px; border-radius: 4px; border: 1px solid rgba(20, 184, 166, 0.3); margin-left: 4px;">⚡ Пройдена блиц-оценка</span>`;
            } else if (isFullGuide) {
                tagsHtml += `<span style="display: inline-block; background: rgba(52, 211, 153, 0.15); color: #34d399; font-size: 11px; padding: 2px 6px; border-radius: 4px; border: 1px solid rgba(52, 211, 153, 0.3); margin-left: 4px;">📖 Есть подробный гайд</span>`;
            } else if (isQuickAudit || comment.length <= 1000) {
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

async function selectTableItem(id) {
    const isSwitchingItem = selectedTableItemId !== id;
    selectedTableItemId = id;
    panelBackStack = [];
    updatePanelBackButton();

    if (isSwitchingItem) {
        resetMedianRunsToDefault();
    }

    document.querySelectorAll('#evaluatedTableBody tr').forEach(tr => tr.classList.remove('selected-row'));
    const activeRow = document.getElementById(`eval-row-${id}`);
    if (activeRow) activeRow.classList.add('selected-row');

    await loadPanelItemOnly(id);
}

async function loadPanelItemOnly(id) {
    const isSwitchingPanelItem = selectedPanelItemId !== null && selectedPanelItemId !== id;
    selectedPanelItemId = id;
    if (isSwitchingPanelItem) {
        resetMedianRunsToDefault();
    }

    toggleEditComment(false);
    toggleEditList(false);

    if (currentCardController) currentCardController.abort();
    if (currentNearbyController) currentNearbyController.abort();
    if (currentPhotosController) currentPhotosController.abort();
    currentCardController = new AbortController();

    let item;
    try {
        const res = await fetch(`/api/evaluated/${id}`, {
            signal: currentCardController.signal
        });
        if (!res.ok) return;
        item = await res.json();
    } catch (err) {
        if (err.name === 'AbortError') return;
        console.error('Ошибка загрузки карточки:', err);
        return;
    }

    if (selectedPanelItemId !== id) return;
    currentPanelItemObj = item;

    const panel = document.getElementById('previewPanel');
    panel.style.display = 'flex';

    const archiveMark = item.hidden === 1 ? ' [Архив]' : '';
    document.getElementById('panelTitle').innerText = item.name + (item.original_name ? ` (${item.original_name})` : '') + archiveMark;

    document.getElementById('panelTargetListName').innerText = item.list_name || 'Хочу посетить';
    document.getElementById('panelTargetListInput').value = item.list_name || 'Хочу посетить';

    currentPanelPhotos = Array.isArray(item.images) && item.images.length
        ? item.images
        : (item.image ? [item.image] : []);
    currentPanelPhotoIdx = 0;
    renderPanelGallery();
    updateFetchPhotosButtonState(id);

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

    const logBtn = document.getElementById('btnViewScoreLog');
    if (logBtn) {
        const hasLog = Boolean(item.score_log && item.score_log.trim() !== '');
        logBtn.style.display = hasLog ? 'inline-block' : 'none';
    }

    const commentText = item.rating_comment || '';
    document.getElementById('panelTextContent').innerText = commentText || 'Нажмите «Экспресс-аудит», чтобы оценить перспективность объекта.';
    document.getElementById('panelTextEditArea').value = commentText;

    loadNearbyItems(id);
}

function openScoreLogModal() {
    if (!currentPanelItemObj || !currentPanelItemObj.score_log) return;
    const modal = document.getElementById('scoreLogModal');
    const titleEl = document.getElementById('scoreLogModalTitle');
    const bodyEl = document.getElementById('scoreLogModalBody');
    if (!modal || !titleEl || !bodyEl) return;

    const titleText = currentPanelItemObj.name + (currentPanelItemObj.original_name ? ` (${currentPanelItemObj.original_name})` : '');
    titleEl.innerText = `📊 Лог оценки: ${titleText}`;
    bodyEl.textContent = currentPanelItemObj.score_log;
    modal.style.display = 'flex';
}

function closeScoreLogModal() {
    const modal = document.getElementById('scoreLogModal');
    if (modal) modal.style.display = 'none';
}

async function copyScoreLogText() {
    const bodyEl = document.getElementById('scoreLogModalBody');
    const btn = document.getElementById('btnCopyScoreLog');
    const textToCopy = bodyEl ? bodyEl.textContent : '';
    if (!textToCopy) return;

    const originalHtml = btn ? btn.innerHTML : '';
    try {
        await navigator.clipboard.writeText(textToCopy);
    } catch (err) {
        const textarea = document.createElement('textarea');
        textarea.value = textToCopy;
        textarea.style.position = 'fixed';
        textarea.style.opacity = '0';
        document.body.appendChild(textarea);
        textarea.select();
        document.execCommand('copy');
        document.body.removeChild(textarea);
    }
    if (btn) {
        btn.innerHTML = '✓ Скопировано';
        btn.style.color = '#4ade80';
        setTimeout(() => {
            btn.innerHTML = originalHtml;
            btn.style.color = '';
        }, 1500);
    }
}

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

    if (currentNearbyController) currentNearbyController.abort();
    currentNearbyController = new AbortController();

    try {
        const res = await fetch(`/api/evaluated/${id}/nearby?radius_km=100&limit=5`, {
            signal: currentNearbyController.signal
        });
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
        if (e.name === 'AbortError') return;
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

    const searchSel = document.getElementById('searchModelSelect');
    const scoreSel = document.getElementById('scoreModelSelect');
    const guideSel = document.getElementById('guideModelSelect');
    const runsSel = document.getElementById('medianRunsSelect');
    const obsCb = document.getElementById('visualObsEnabled');
    const obsSel = document.getElementById('visualObsModelSelect');

    const selectedSearchModel = searchSel ? searchSel.value : 'none';
    const selectedScoreModel = scoreSel ? scoreSel.value : '';
    const selectedGuideModel = guideSel ? guideSel.value : '';
    const rawRuns = runsSel ? runsSel.value : 'auto';
    const selectedMedianRuns = rawRuns === 'auto' ? null : Math.max(1, Math.min(9, parseInt(rawRuns, 10) || 3));
    const visualObsEnabled = obsCb ? Boolean(obsCb.checked) : (localStorage.getItem(VISUAL_OBS_ENABLED_STORAGE_KEY) === '1');
    const visualObsModel = (obsSel && obsSel.value) || localStorage.getItem(VISUAL_OBS_MODEL_STORAGE_KEY) || '';

    const textDiv = document.getElementById('panelTextContent');
    textDiv.innerText = fullDescription
        ? `🤖 Генерация полного описания:\n1. Поиск: ${selectedSearchModel}\n2. Оценка: ${selectedScoreModel || 'AI'} (${selectedMedianRuns ?? 'auto'} прог.)\n3. Гид: ${selectedGuideModel || 'AI'}${visualObsEnabled ? `\n+ Фото-дескриптор: ${visualObsModel || 'из настроек'}` : ''}...`
        : '⚡ Экспресс-аудит объекта (дешево)...';

    const payload = {
        id: item.id,
        name: item.name,
        original_name: item.original_name || '',
        address: item.address || '',
        full_description: fullDescription,
        model_name: selectedGuideModel,
        search_model: selectedSearchModel,
        score_model: selectedScoreModel,
        guide_model: selectedGuideModel,
        visual_obs_enabled: visualObsEnabled,
        visual_obs_model: visualObsModel,
    };
    if (selectedMedianRuns !== null) {
        payload.median_runs = selectedMedianRuns;
    }

    try {
        const res = await fetch('/api/ai/rate_place', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        const data = await res.json();
        if (res.ok && data.status === 'success') {
            loadPanelItemOnly(selectedPanelItemId);
            loadEvaluatedData();
        } else {
            textDiv.innerText = data.message || 'Ошибка при генерации.';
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
        await loadEvaluatedData();
        if (typeof loadPlacesData === 'function') {
            await loadPlacesData(true);
        }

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
