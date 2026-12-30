function toggleAllSettingsSections(expand) {
    const groups = document.querySelectorAll('#settingsTab details.settings-group');
    groups.forEach(g => {
        g.open = Boolean(expand);
    });
}

async function populateSettingsModelSelects(selectedGuide, selectedUtility, selectedVisualObs) {
    const guideSel = document.getElementById('cfgDefaultGuideModel');
    const utilSel = document.getElementById('cfgUtilityModel');
    const obsSel = document.getElementById('cfgVisualObsModel');
    if (!guideSel || !utilSel) return;

    let models = [];
    try {
        const src = (typeof _cachedModelsCatalog !== 'undefined' && _cachedModelsCatalog?.models)
            ? _cachedModelsCatalog.models
            : null;
        if (src) {
            models = src;
        } else {
            const res = await fetch('/api/ai/models/catalog');
            if (res.ok) {
                const cat = await res.json();
                if (typeof _cachedModelsCatalog !== 'undefined') {
                    _cachedModelsCatalog = cat;
                }
                models = cat.models || [];
            }
        }
    } catch (_) {
        models = [];
    }

    const fillSelect = (sel, currentVal, fallbackVal) => {
        const target = (currentVal || fallbackVal || '').trim();
        const opts = models.map(m => {
            const statusSuffix = (m.status && m.status !== 'active') ? ` [${m.status}]` : '';
            const label = m.label ? `${m.id} — ${m.label}${statusSuffix}` : `${m.id}${statusSuffix}`;
            return `<option value="${escapeHtml(m.id)}">${escapeHtml(label)}</option>`;
        });

        if (target && !models.some(m => m.id === target)) {
            opts.unshift(`<option value="${escapeHtml(target)}">${escapeHtml(target)} (нет в каталоге)</option>`);
        }
        if (!opts.length && target) {
            opts.push(`<option value="${escapeHtml(target)}">${escapeHtml(target)}</option>`);
        }
        if (!opts.length) {
            opts.push('<option value="">— не задано —</option>');
        }

        sel.innerHTML = opts.join('');
        if (target) sel.value = target;
    };

    fillSelect(guideSel, selectedGuide, '');
    fillSelect(utilSel, selectedUtility, '');
    if (obsSel) {
        fillSelect(obsSel, selectedVisualObs, '');
    }
}

async function loadSettingsData() {
    const statusEl = document.getElementById('settingsStatus');
    if (statusEl) {
        statusEl.className = 'status-message';
        statusEl.style.display = 'none';
        statusEl.innerText = '';
    }

    try {
        const res = await fetch('/api/settings');
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();

        const proxyObj = (data && typeof data.proxy === 'object') ? data.proxy : null;
        const applyObj = (proxyObj && typeof proxyObj.apply_to === 'object') ? proxyObj.apply_to : null;
        const appObj = (data && typeof data.app === 'object') ? data.app : data;

        const proxyEnabled = proxyObj ? proxyObj.enabled : data.proxy_enabled;
        const proxyServer = proxyObj ? proxyObj.server : data.proxy_server;
        const proxyUsername = proxyObj ? proxyObj.username : data.proxy_username;
        const hasPassword = proxyObj ? Boolean(proxyObj.has_password) : Boolean(data.proxy_has_password);

        document.getElementById('cfgProxyEnabled').checked = Boolean(proxyEnabled);
        document.getElementById('cfgProxyServer').value = proxyServer || '';
        document.getElementById('cfgProxyUsername').value = proxyUsername || '';
        document.getElementById('cfgProxyPassword').value = '';
        document.getElementById('cfgProxyClearPassword').checked = false;

        document.getElementById('cfgProxyApplyScrapers').checked =
            (applyObj ? applyObj.scrapers : data.proxy_apply_to_scrapers) !== false;
        document.getElementById('cfgProxyApplyMaps').checked =
            (applyObj ? applyObj.maps : data.proxy_apply_to_maps) !== false;
        document.getElementById('cfgProxyApplyHttp').checked =
            (applyObj ? applyObj.http : data.proxy_apply_to_http) !== false;

        const pwState = document.getElementById('cfgProxyPwState');
        if (pwState) {
            if (hasPassword) {
                pwState.innerText = '(сохранён)';
                pwState.style.color = '#4ade80';
            } else {
                pwState.innerText = '(не задан)';
                pwState.style.color = '#9ca3af';
            }
        }

        document.getElementById('cfgTripDefaultLimit').value = appObj.trip_default_limit ?? 150;
        document.getElementById('cfgTripMaxStuck').value = appObj.trip_max_stuck ?? 10;
        document.getElementById('cfgTripPhotoLimit').value = appObj.trip_photo_limit ?? 12;
        document.getElementById('cfgGeoMaxDistanceKm').value = appObj.geo_max_distance_km ?? 25;
        document.getElementById('cfgDedupDistance').value = appObj.dedup_distance_meters ?? 150;
        document.getElementById('cfgNearbyRadius').value = appObj.nearby_default_radius_km ?? 100;
        document.getElementById('cfgNearbyMinRating').value = appObj.nearby_min_rating ?? 7.5;
        document.getElementById('cfgWorldMustSeeMinRating').value = appObj.world_must_see_min_rating ?? 8.0;
        document.getElementById('cfgNominatimRateLimit').value = appObj.nominatim_rate_limit_sec ?? 1.1;

        await populateSettingsModelSelects(
            appObj.default_guide_model || '',
            appObj.utility_model || '',
            appObj.visual_obs_model || ''
        );

        const obsCountEl = document.getElementById('cfgVisualObsPhotoCount');
        if (obsCountEl) obsCountEl.value = appObj.visual_obs_photo_count ?? 3;
        const obsMaxSideEl = document.getElementById('cfgVisualObsMaxSide');
        if (obsMaxSideEl) obsMaxSideEl.value = appObj.visual_obs_max_side ?? 768;
        const obsQualityEl = document.getElementById('cfgVisualObsJpegQuality');
        if (obsQualityEl) obsQualityEl.value = appObj.visual_obs_jpeg_quality ?? 65;
        const obsDumpEl = document.getElementById('cfgVisualObsDumpToFile');
        if (obsDumpEl) obsDumpEl.checked = appObj.visual_obs_dump_to_file !== false;

        document.getElementById('cfgGeminiCacheTtl').value = appObj.gemini_cache_ttl_sec ?? 2700;
        document.getElementById('cfgLlmTimeout').value = appObj.llm_request_timeout_sec ?? 90;

        document.getElementById('cfgMedianScoreRuns').value = appObj.median_score_runs ?? 5;
        document.getElementById('cfgScoreRunPause').value = appObj.score_run_pause_sec ?? 1.5;
        document.getElementById('cfgScoreMaxWorkers').value = appObj.score_max_workers ?? 4;
        document.getElementById('cfgGuideMaxChars').value = appObj.guide_max_chars ?? 3990;
        document.getElementById('cfgCompressMaxTokens').value = appObj.compress_max_tokens ?? 1500;

        document.getElementById('cfgGuideMaxTokensHigh').value = appObj.guide_max_tokens_high ?? 8192;
        document.getElementById('cfgGuideMaxTokensStd').value = appObj.guide_max_tokens_std ?? 4096;
        document.getElementById('cfgGeminiThinkingBudget').value = appObj.gemini_thinking_budget ?? 512;
        document.getElementById('cfgGemini4ThinkingLevel').value = appObj.gemini_4_thinking_level || 'LOW';

        const dsEffortEl = document.getElementById('cfgDeepseekThinkingEffort');
        if (dsEffortEl) dsEffortEl.value = appObj.deepseek_thinking_effort || 'auto';
        const dsScoreEffortEl = document.getElementById('cfgDeepseekScoreThinkingEffort');
        if (dsScoreEffortEl) dsScoreEffortEl.value = appObj.deepseek_score_thinking_effort || 'auto';
        const dsGuideEffortEl = document.getElementById('cfgDeepseekGuideThinkingEffort');
        if (dsGuideEffortEl) dsGuideEffortEl.value = appObj.deepseek_guide_thinking_effort || 'auto';

        const oaiEffortEl = document.getElementById('cfgOpenaiThinkingEffort');
        if (oaiEffortEl) oaiEffortEl.value = appObj.openai_thinking_effort || 'auto';
        const oaiScoreEffortEl = document.getElementById('cfgOpenaiScoreThinkingEffort');
        if (oaiScoreEffortEl) oaiScoreEffortEl.value = appObj.openai_score_thinking_effort || 'auto';
        const oaiGuideEffortEl = document.getElementById('cfgOpenaiGuideThinkingEffort');
        if (oaiGuideEffortEl) oaiGuideEffortEl.value = appObj.openai_guide_thinking_effort || 'auto';

        document.getElementById('cfgBlitzMaxTokens').value = appObj.blitz_max_tokens ?? 450;
        document.getElementById('cfgAuditMaxTokens').value = appObj.audit_max_tokens ?? 240;

        document.getElementById('cfgSearchApiCount').value = appObj.search_api_count ?? 8;
        document.getElementById('cfgSearchRerankMin').value = appObj.search_rerank_min_score ?? 1.2;
        document.getElementById('cfgSearchMaxResults').value = appObj.search_max_results ?? 5;
        document.getElementById('cfgSearchFallbackResults').value = appObj.search_fallback_results ?? 4;
        document.getElementById('cfgSearchMaxTotalChars').value = appObj.search_max_total_chars ?? 5000;
        document.getElementById('cfgSearchMaxPerItemChars').value = appObj.search_max_per_item_chars ?? 1000;
        document.getElementById('cfgSearchDedupThreshold').value = appObj.search_dedup_threshold ?? 0.8;
        document.getElementById('cfgSearchTimeout').value = appObj.search_timeout_sec ?? 15;
        document.getElementById('cfgSearchOverflowMargin').value = appObj.search_item_overflow_margin ?? 100;
        document.getElementById('cfgSearchNeedContent').checked = appObj.search_need_content !== false;
        document.getElementById('cfgSearchDumpToFile').checked = Boolean(data.search_dump_to_file ?? appObj.search_dump_to_file);

        document.getElementById('cfgBlitzChunkSize').value = appObj.blitz_chunk_size ?? 15;
        document.getElementById('cfgAiWorkers').value = appObj.ai_executor_workers ?? appObj.ai_workers ?? 4;
        document.getElementById('cfgAiTimeout').value = appObj.ai_endpoint_timeout_sec ?? 240;
        document.getElementById('cfgDbTimeout').value = appObj.db_timeout_sec ?? 30;
    } catch (e) {
        if (statusEl) {
            statusEl.className = 'status-message error';
            statusEl.style.display = 'block';
            statusEl.innerText = 'Ошибка загрузки настроек: ' + e.message;
        }
    }
}

async function saveSettingsData() {
    const btn = document.getElementById('btnSaveSettings');
    const statusEl = document.getElementById('settingsStatus');
    const prevText = btn ? btn.textContent : '';
    if (btn) {
        btn.disabled = true;
        btn.classList.add('is-saving');
        btn.textContent = '⏳ Сохранение...';
    }

    const rawPassword = document.getElementById('cfgProxyPassword').value;
    const clearPassword = document.getElementById('cfgProxyClearPassword').checked;
    const requestedScoreEffort = (document.getElementById('cfgDeepseekScoreThinkingEffort')?.value || 'auto').toLowerCase();
    const requestedGuideEffort = (document.getElementById('cfgDeepseekGuideThinkingEffort')?.value || 'auto').toLowerCase();
    const requestedOpenaiEffort = (document.getElementById('cfgOpenaiThinkingEffort')?.value || 'auto').toLowerCase();
    const requestedOpenaiScoreEffort = (document.getElementById('cfgOpenaiScoreThinkingEffort')?.value || 'auto').toLowerCase();
    const requestedOpenaiGuideEffort = (document.getElementById('cfgOpenaiGuideThinkingEffort')?.value || 'auto').toLowerCase();

    const payload = {
        proxy_enabled: document.getElementById('cfgProxyEnabled').checked,
        proxy_server: document.getElementById('cfgProxyServer').value.trim(),
        proxy_username: document.getElementById('cfgProxyUsername').value.trim(),
        proxy_clear_password: clearPassword,
        proxy_apply_to_scrapers: document.getElementById('cfgProxyApplyScrapers').checked,
        proxy_apply_to_maps: document.getElementById('cfgProxyApplyMaps').checked,
        proxy_apply_to_http: document.getElementById('cfgProxyApplyHttp').checked,

        trip_default_limit: parseInt(document.getElementById('cfgTripDefaultLimit').value, 10),
        trip_max_stuck: parseInt(document.getElementById('cfgTripMaxStuck').value, 10),
        trip_photo_limit: parseInt(document.getElementById('cfgTripPhotoLimit').value, 10),
        geo_max_distance_km: parseFloat(document.getElementById('cfgGeoMaxDistanceKm').value),
        dedup_distance_meters: parseFloat(document.getElementById('cfgDedupDistance').value),
        nearby_default_radius_km: parseFloat(document.getElementById('cfgNearbyRadius').value),
        nearby_min_rating: parseFloat(document.getElementById('cfgNearbyMinRating').value),
        world_must_see_min_rating: parseFloat(document.getElementById('cfgWorldMustSeeMinRating').value),
        nominatim_rate_limit_sec: parseFloat(document.getElementById('cfgNominatimRateLimit').value),

        default_guide_model: document.getElementById('cfgDefaultGuideModel').value.trim(),
        utility_model: document.getElementById('cfgUtilityModel').value.trim(),
        visual_obs_model: (document.getElementById('cfgVisualObsModel')?.value || '').trim(),
        visual_obs_photo_count: parseInt(document.getElementById('cfgVisualObsPhotoCount')?.value, 10) || 3,
        visual_obs_max_side: parseInt(document.getElementById('cfgVisualObsMaxSide')?.value, 10) || 768,
        visual_obs_jpeg_quality: parseInt(document.getElementById('cfgVisualObsJpegQuality')?.value, 10) || 65,
        visual_obs_dump_to_file: Boolean(document.getElementById('cfgVisualObsDumpToFile')?.checked),
        gemini_cache_ttl_sec: parseInt(document.getElementById('cfgGeminiCacheTtl').value, 10),
        llm_request_timeout_sec: parseFloat(document.getElementById('cfgLlmTimeout').value),

        median_score_runs: parseInt(document.getElementById('cfgMedianScoreRuns').value, 10),
        score_run_pause_sec: parseFloat(document.getElementById('cfgScoreRunPause').value),
        score_max_workers: parseInt(document.getElementById('cfgScoreMaxWorkers').value, 10),
        guide_max_chars: parseInt(document.getElementById('cfgGuideMaxChars').value, 10),
        compress_max_tokens: parseInt(document.getElementById('cfgCompressMaxTokens').value, 10),

        guide_max_tokens_high: parseInt(document.getElementById('cfgGuideMaxTokensHigh').value, 10),
        guide_max_tokens_std: parseInt(document.getElementById('cfgGuideMaxTokensStd').value, 10),
        gemini_thinking_budget: parseInt(document.getElementById('cfgGeminiThinkingBudget').value, 10),
        gemini_4_thinking_level: document.getElementById('cfgGemini4ThinkingLevel').value,
        deepseek_thinking_effort: (document.getElementById('cfgDeepseekThinkingEffort')?.value || 'auto').toLowerCase(),
        deepseek_score_thinking_effort: requestedScoreEffort,
        deepseek_guide_thinking_effort: requestedGuideEffort,
        openai_thinking_effort: requestedOpenaiEffort,
        openai_score_thinking_effort: requestedOpenaiScoreEffort,
        openai_guide_thinking_effort: requestedOpenaiGuideEffort,
        blitz_max_tokens: parseInt(document.getElementById('cfgBlitzMaxTokens').value, 10),
        audit_max_tokens: parseInt(document.getElementById('cfgAuditMaxTokens').value, 10),

        search_api_count: parseInt(document.getElementById('cfgSearchApiCount').value, 10),
        search_rerank_min_score: parseFloat(document.getElementById('cfgSearchRerankMin').value),
        search_max_results: parseInt(document.getElementById('cfgSearchMaxResults').value, 10),
        search_fallback_results: parseInt(document.getElementById('cfgSearchFallbackResults').value, 10),
        search_max_total_chars: parseInt(document.getElementById('cfgSearchMaxTotalChars').value, 10),
        search_max_per_item_chars: parseInt(document.getElementById('cfgSearchMaxPerItemChars').value, 10),
        search_dedup_threshold: parseFloat(document.getElementById('cfgSearchDedupThreshold').value),
        search_timeout_sec: parseFloat(document.getElementById('cfgSearchTimeout').value),
        search_item_overflow_margin: parseInt(document.getElementById('cfgSearchOverflowMargin').value, 10),
        search_need_content: document.getElementById('cfgSearchNeedContent').checked,
        search_dump_to_file: document.getElementById('cfgSearchDumpToFile').checked,

        blitz_chunk_size: parseInt(document.getElementById('cfgBlitzChunkSize').value, 10),
        ai_executor_workers: parseInt(document.getElementById('cfgAiWorkers').value, 10),
        ai_endpoint_timeout_sec: parseFloat(document.getElementById('cfgAiTimeout').value),
        db_timeout_sec: parseFloat(document.getElementById('cfgDbTimeout').value),
    };

    if (rawPassword !== '') {
        payload.proxy_password = rawPassword;
    }

    try {
        const res = await fetch('/api/settings', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.message || data.detail || `HTTP ${res.status}`);

        const saved = (data && typeof data.settings === 'object') ? data.settings : data;
        await loadSettingsData();

        if (statusEl) {
            const actualScore = saved?.deepseek_score_thinking_effort;
            const actualGuide = saved?.deepseek_guide_thinking_effort;
            const actualOpenai = saved?.openai_thinking_effort;
            const actualOpenaiScore = saved?.openai_score_thinking_effort;
            const actualOpenaiGuide = saved?.openai_guide_thinking_effort;
            if (
                actualScore !== requestedScoreEffort ||
                actualGuide !== requestedGuideEffort ||
                actualOpenai !== requestedOpenaiEffort ||
                actualOpenaiScore !== requestedOpenaiScoreEffort ||
                actualOpenaiGuide !== requestedOpenaiGuideEffort
            ) {
                statusEl.className = 'status-message error';
                statusEl.style.display = 'block';
                statusEl.innerText = `Сохранено с отличием: ds(score=${actualScore}, guide=${actualGuide}), openai(base=${actualOpenai}, score=${actualOpenaiScore}, guide=${actualOpenaiGuide}).`;
            } else {
                statusEl.className = 'status-message success';
                statusEl.style.display = 'block';
                statusEl.innerText = '✓ Настройки сохранены и применены.';
            }
        }
    } catch (e) {
        if (statusEl) {
            statusEl.className = 'status-message error';
            statusEl.style.display = 'block';
            statusEl.innerText = 'Ошибка сохранения: ' + e.message;
        }
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.classList.remove('is-saving');
            btn.textContent = prevText || '💾 Сохранить настройки';
        }
    }
}