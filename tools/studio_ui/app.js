/* Botanist Studio V2 Frontend Application */
let currentLeftTab = 'candidates';
let confirmedCandidates = {};
let selectedAssets = {};
let selectedV36Plants = {};
let allAssets = [];
let video36Items = [];
let video36ById = {};
let video36QaCounts = { PASS: 0, WARN: 0, FAIL: 0, UNCHECKED: 0 };
let video36SurfaceCounts = { ready: 0, missing: 0 };
let video36QueueData = { queue_ids: [], items: [], unbuilt_2d: [], unbuilt_2d_count: 0 };
let surfaceProfilesPayload = null;
let currentAssetFilter = 'video36';
let currentV36QaFilter = 'all';
let activeModalVariant = null;
let modalLayerFilters = [];
let isReslicingInProgress = false;
let userToggledDrawer = false;
let drawerIsOpen = false;
let batchSurfPollTimer = null;

function escapeHtml(str) {
    return String(str ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
}

function toggleCandidatesDrawer(forceState) {
    if (typeof forceState === 'boolean') {
        drawerIsOpen = forceState;
    } else {
        drawerIsOpen = !drawerIsOpen;
    }
    userToggledDrawer = true;
    applyDrawerState();
}

function applyDrawerState() {
    const drawer = document.getElementById('candidatesDrawer');
    const btn = document.getElementById('drawerToggleBtn');
    if (drawer) drawer.classList.toggle('is-open', drawerIsOpen);
    if (btn) btn.setAttribute('aria-expanded', drawerIsOpen ? 'true' : 'false');
}

function setReslicingState(inProgress, targetKeys = []) {
    isReslicingInProgress = inProgress;
    const aGal = document.getElementById('assetsGallery');
    if (aGal) {
        aGal.classList.toggle('reslicing-locked', Boolean(inProgress));
    }
    if (!inProgress) {
        document.querySelectorAll('.img-spinner-overlay').forEach(el => el.remove());
        document.querySelectorAll('.card.is-upgrading').forEach(el => el.classList.remove('is-upgrading'));
        return;
    }
    targetKeys.forEach(key => {
        const card = document.querySelector(`.card[data-asset-key="${key}"]`);
        if (card) {
            card.classList.add('is-upgrading');
            const imgWrap = card.querySelector('.img-container');
            if (imgWrap && !imgWrap.querySelector('.img-spinner-overlay')) {
                const overlay = document.createElement('div');
                overlay.className = 'img-spinner-overlay';
                overlay.innerHTML = `
                    <div class="spinner-circle"></div>
                    <span class="spinner-text">真彩升级中...</span>
                `;
                imgWrap.appendChild(overlay);
            }
        }
    });
}

function toggleSelectAssetCard(plantName, variantId, isTrueColor, title, card) {
    if (isReslicingInProgress) return;
    const key = `${plantName}__${variantId}`;
    if (selectedAssets[key]) {
        delete selectedAssets[key];
        card.classList.remove('selected-asset');
    } else {
        selectedAssets[key] = {
            plant_name: plantName,
            variant_id: variantId,
            true_color: isTrueColor,
            title: title
        };
        card.classList.add('selected-asset');
    }
    updateSelectedAssetsUI();
}

function updateSelectedAssetsUI() {
    const is2dMode = currentAssetFilter === 'all' || currentAssetFilter === 'enabled' || currentAssetFilter === 'disabled';
    const allSelected = is2dMode ? Object.values(selectedAssets) : [];
    const grayscaleSelected = allSelected.filter(a => !a.true_color);
    const countEl = document.getElementById('selectedGrayscaleCount');
    const batchBtn = document.getElementById('batchResliceBtn');
    if (countEl) countEl.innerText = grayscaleSelected.length;
    if (batchBtn) {
        batchBtn.style.display = grayscaleSelected.length > 0 ? 'inline-flex' : 'none';
    }

    const disableBtn = document.getElementById('batchDisableBtn');
    const enableBtn = document.getElementById('batchEnableBtn');
    const disableCountEl = document.getElementById('selectedDisableCount');
    const enableCountEl = document.getElementById('selectedEnableCount');
    if (disableCountEl) disableCountEl.innerText = allSelected.length;
    if (enableCountEl) enableCountEl.innerText = allSelected.length;
    if (disableBtn) disableBtn.style.display = allSelected.length > 0 ? 'inline-flex' : 'none';
    if (enableBtn) enableBtn.style.display = allSelected.length > 0 ? 'inline-flex' : 'none';

    document.querySelectorAll('.card[data-asset-key]').forEach(card => {
        const key = card.getAttribute('data-asset-key');
        card.classList.toggle('selected-asset', Boolean(selectedAssets[key]));
    });
}

function updateSelectedV36UI() {
    const count = Object.keys(selectedV36Plants).length;
    const el = document.getElementById('v36SurfSelectedCount');
    if (el) el.innerText = `已选 ${count} 株`;
    document.querySelectorAll('.card[data-v36-id]').forEach(card => {
        const pid = card.getAttribute('data-v36-id');
        const checked = Boolean(selectedV36Plants[pid]);
        card.classList.toggle('selected-asset', checked);
        const chk = card.querySelector('.v36-card-select-chk');
        if (chk) chk.checked = checked;
    });
}

function toggleSelectV36Plant(plantId, explicitState) {
    if (!plantId) return;
    const next = typeof explicitState === 'boolean' ? explicitState : !selectedV36Plants[plantId];
    if (next) selectedV36Plants[plantId] = true;
    else delete selectedV36Plants[plantId];
    updateSelectedV36UI();
}

function getFilteredVideo36Items() {
    const seen = new Set();
    const out = [];
    video36Items.forEach(v36 => {
        if (!v36 || !v36.plant_id || seen.has(v36.plant_id)) return;
        if (!(v36.has_atlas || v36.has_prep || v36.has_video)) return;
        seen.add(v36.plant_id);
        if (currentV36QaFilter === 'PASS' && !(v36.has_atlas && v36.qa_status === 'PASS')) return;
        if (currentV36QaFilter === 'WARN' && !(v36.has_atlas && v36.qa_status === 'WARN')) return;
        if (currentV36QaFilter === 'FAIL' && !(v36.has_atlas && v36.qa_status === 'FAIL')) return;
        if (currentV36QaFilter === 'draft' && !(v36.has_atlas && !v36.published)) return;
        if (currentV36QaFilter === 'published' && !(v36.has_atlas && v36.published)) return;
        if (currentV36QaFilter === 'surf_ready' && !(v36.has_atlas && v36.has_surface_map)) return;
        if (currentV36QaFilter === 'surf_missing' && !(v36.has_atlas && !v36.has_surface_map)) return;
        out.push(v36);
    });
    return out;
}

function selectVisibleVideo36Assets() {
    getFilteredVideo36Items().forEach(it => {
        if (it.has_atlas) selectedV36Plants[it.plant_id] = true;
    });
    updateSelectedV36UI();
}

function selectMissingSurfaceAssets() {
    selectedV36Plants = {};
    video36Items.forEach(it => {
        if (it && it.has_atlas && !it.has_surface_map) {
            selectedV36Plants[it.plant_id] = true;
        }
    });
    updateSelectedV36UI();
}

function clearSelectedVideo36Assets() {
    selectedV36Plants = {};
    updateSelectedV36UI();
}

function setAssetFilter(filter) {
    currentAssetFilter = filter || 'video36';
    document.querySelectorAll('#assetFilterPills .filter-pill').forEach(btn => {
        btn.classList.toggle('active', btn.getAttribute('data-filter') === currentAssetFilter);
    });
    const qPanel = document.getElementById('v36QueuePanel');
    const aGal = document.getElementById('assetsGallery');
    if (qPanel) qPanel.style.display = currentAssetFilter === 'queue' ? 'flex' : 'none';
    if (aGal) aGal.style.display = currentAssetFilter === 'queue' ? 'none' : 'grid';

    const mainTitle = document.querySelector('.main-title');
    if (mainTitle) {
        if (currentAssetFilter === 'video36') mainTitle.innerText = '🔄 36F 立体资产工厂';
        else if (currentAssetFilter === 'queue') mainTitle.innerText = '📋 待 36F 生产队列';
        else mainTitle.innerText = '📦 2D 资产库';
    }
    updateV36QaTriageBar();
    if (currentAssetFilter === 'queue') {
        loadVideo36Queue();
    } else {
        renderAssetsGallery();
    }
}

function setV36QaFilter(qaFilter) {
    currentV36QaFilter = qaFilter || 'all';
    document.querySelectorAll('#v36QaFilterPills .v36-qa-pill').forEach(btn => {
        btn.classList.toggle('active', btn.getAttribute('data-qa-filter') === currentV36QaFilter);
    });
    renderAssetsGallery();
}

function updateTopSummaryStats() {
    const el = document.getElementById('topSummaryStats');
    const qBadge = document.getElementById('queueTabBadge');
    const builtItems = video36Items.filter(it => it && (it.has_atlas || it.has_prep || it.has_video));
    const pubCount = builtItems.filter(it => it.has_atlas && it.published).length;
    const surfCount = builtItems.filter(it => it.has_atlas && it.has_surface_map).length;
    const qCount = (video36QueueData.queue_ids || []).length;
    if (qBadge) qBadge.innerText = String(qCount);
    if (el) {
        el.innerText = `36F: ${builtItems.length} · 🌐 ${pubCount} · 🎨 ${surfCount} · 📋 ${qCount}`;
    }
}

function updateV36QaTriageBar() {
    const bar = document.getElementById('v36QaTriageBar');
    if (!bar) return;
    bar.style.display = currentAssetFilter === 'video36' ? 'flex' : 'none';

    let cAll = 0, cPass = 0, cWarn = 0, cFail = 0, cDraft = 0, cPub = 0, cEligible = 0, cSurfReady = 0, cSurfMissing = 0;
    const seenPids = new Set();
    video36Items.forEach(v36 => {
        if (!v36 || !v36.plant_id || seenPids.has(v36.plant_id)) return;
        if (!(v36.has_atlas || v36.has_prep || v36.has_video)) return;
        seenPids.add(v36.plant_id);
        cAll += 1;
        if (v36.has_atlas) {
            const st = v36.qa_status || 'UNCHECKED';
            if (st === 'PASS') cPass += 1;
            else if (st === 'WARN') cWarn += 1;
            else if (st === 'FAIL') cFail += 1;
            if (v36.published) cPub += 1;
            else cDraft += 1;
            if (!v36.published && st === 'PASS' && Number(v36.cell_w || 0) >= 440) {
                cEligible += 1;
            }
            if (v36.has_surface_map) cSurfReady += 1;
            else cSurfMissing += 1;
        }
    });

    const setTxt = (id, val) => {
        const el = document.getElementById(id);
        if (el) el.innerText = String(val);
    };
    setTxt('v36QaCountAll', cAll);
    setTxt('v36QaCountPass', cPass);
    setTxt('v36QaCountWarn', cWarn);
    setTxt('v36QaCountFail', cFail);
    setTxt('v36QaCountDraft', cDraft);
    setTxt('v36QaCountPublished', cPub);
    setTxt('v36SurfCountReady', cSurfReady);
    setTxt('v36SurfCountMissing', cSurfMissing);

    const batchBtn = document.getElementById('v36BatchPublishBtn');
    if (batchBtn) {
        batchBtn.innerText = `🚀 批量发布 🟢 达标草稿 (${cEligible})`;
    }
    updateTopSummaryStats();
}

function showV36QaToast(msg, isError = false) {
    const el = document.getElementById('v36QaToast');
    if (!el) return;
    el.innerText = msg || '';
    el.style.color = isError ? '#ff7b72' : '#7ee787';
}

function runVideo36QaAudit(singlePlantId = null) {
    const btn = document.getElementById('v36QaAuditBtn');
    if (btn) {
        btn.disabled = true;
        btn.innerText = '⏳ QA 体检中...';
    }
    showV36QaToast(singlePlantId ? `正在体检 ${singlePlantId}...` : '正在全量 QA 体检...');
    const payload = singlePlantId ? { plant_id: singlePlantId } : {};
    fetch('/api/video36/qa_audit', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
    }).then(res => res.json().then(body => ({ ok: res.ok, body }))).then(({ ok, body }) => {
        if (!ok || !body.ok) {
            showV36QaToast('❌ QA 体检失败: ' + (body.error || '未知错误'), true);
            alert('❌ QA 体检失败: ' + (body.error || '未知错误'));
            return;
        }
        const c = body.counts || {};
        showV36QaToast(`✅ 体检 ${body.total || 0} 株: 🟢${c.PASS || 0} 🟡${c.WARN || 0} 🔴${c.FAIL || 0}`);
        loadVideo36List();
    }).catch(err => {
        showV36QaToast('❌ 网络错误: ' + err, true);
        alert('网络错误: ' + err);
    }).finally(() => {
        if (btn) {
            btn.disabled = false;
            btn.innerText = '🔍 全量 QA 体检';
        }
    });
}

function batchPublishVideo36PassDrafts() {
    const eligible = video36Items.filter(
        it => it && it.has_atlas && !it.published && it.qa_status === 'PASS' && Number(it.cell_w || 0) >= 440
    );
    if (eligible.length === 0) {
        alert('当前没有满足【440px + 🟢 PASS + 未发布草稿】条件的 36F 资产可批量发布。\n如尚未体检，请先点击【🔍 全量 QA 体检】。');
        return;
    }
    if (!confirm(`确定将 ${eligible.length} 株达标草稿（440px + 🟢 PASS）批量发布到花园 36F 索引吗？`)) {
        return;
    }
    const btn = document.getElementById('v36BatchPublishBtn');
    if (btn) btn.disabled = true;
    showV36QaToast('⏳ 正在批量发布达标草稿...');
    fetch('/api/video36/publish_batch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ only_pass_drafts: true }),
    }).then(res => res.json().then(body => ({ ok: res.ok, body }))).then(({ ok, body }) => {
        if (!ok || !body.ok) {
            showV36QaToast('❌ 批量发布失败: ' + (body.error || ''), true);
            alert('❌ 批量发布失败: ' + (body.error || '未知错误'));
            return;
        }
        const skippedLen = Array.isArray(body.skipped) ? body.skipped.length : 0;
        showV36QaToast(`🚀 已发布 ${body.published_count || 0} 株（跳过 ${skippedLen} 株）`);
        loadVideo36List();
    }).catch(err => {
        showV36QaToast('❌ 网络错误: ' + err, true);
        alert('网络错误: ' + err);
    }).finally(() => {
        if (btn) btn.disabled = false;
    });
}

function runBatchSurfaceMap() {
    const selectedIds = Object.keys(selectedV36Plants).filter(pid => {
        const it = video36ById[pid];
        return it && it.has_atlas;
    });
    const targetIds = selectedIds.length > 0
        ? selectedIds
        : video36Items.filter(it => it && it.has_atlas && !it.has_surface_map).map(it => it.plant_id);

    if (targetIds.length === 0) {
        alert('没有可切层的 36F 资产（请先勾选资产，或所有资产均已完成 Surface Map 切层）。');
        return;
    }
    const backend = document.getElementById('v36BatchSurfBackend')?.value || 'gemini_flow';
    const profile = document.getElementById('v36BatchSurfProfile')?.value || 'botanical';
    const forceRefresh = Boolean(document.getElementById('v36BatchSurfForceChk')?.checked);

    if (!confirm(`确定对 ${targetIds.length} 株 36F 资产发起 Surface Map 切层吗？\n后端: ${backend} · Profile: ${profile}`)) {
        return;
    }

    const btn = document.getElementById('v36BatchSurfRunBtn');
    const statusEl = document.getElementById('v36SurfBatchStatus');
    if (btn) btn.disabled = true;
    if (statusEl) {
        statusEl.style.color = '#f2cc60';
        statusEl.innerText = `⏳ 已派发 ${targetIds.length} 株切层任务...`;
    }

    fetch('/api/video36/surface/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            plant_ids: targetIds,
            backend: backend,
            profile: profile,
            force_refresh: forceRefresh,
        }),
    }).then(res => res.json().then(body => ({ ok: res.ok, body }))).then(({ ok, body }) => {
        if (!ok || !body.ok) {
            if (statusEl) {
                statusEl.style.color = '#ff7b72';
                statusEl.innerText = '❌ 启动失败: ' + (body.error || '');
            }
            if (btn) btn.disabled = false;
            return;
        }
        pollBatchSurfaceJob(body.job_id, targetIds.length);
    }).catch(err => {
        if (statusEl) {
            statusEl.style.color = '#ff7b72';
            statusEl.innerText = '❌ 网络错误: ' + err;
        }
        if (btn) btn.disabled = false;
    });
}

function pollBatchSurfaceJob(jobId, totalCount) {
    if (batchSurfPollTimer) clearInterval(batchSurfPollTimer);
    const btn = document.getElementById('v36BatchSurfRunBtn');
    const statusEl = document.getElementById('v36SurfBatchStatus');
    batchSurfPollTimer = setInterval(() => {
        fetch(`/api/video36/jobs/${encodeURIComponent(jobId)}`)
            .then(r => r.json())
            .then(job => {
                const tail = Array.isArray(job.log_tail) && job.log_tail.length > 0
                    ? job.log_tail[job.log_tail.length - 1]
                    : '';
                if (statusEl) {
                    if (job.status === 'running') {
                        statusEl.style.color = '#f2cc60';
                        statusEl.innerText = `⏳ Surface 切层运行中 (${totalCount} 株)... ${tail.slice(0, 48)}`;
                    } else if (job.status === 'succeeded') {
                        statusEl.style.color = '#7ee787';
                        statusEl.innerText = `✅ 批量 Surface Map 切层完成 (${totalCount} 株)`;
                    } else {
                        statusEl.style.color = '#ff7b72';
                        statusEl.innerText = `❌ Surface Map 任务失败 (rc=${job.returncode})`;
                    }
                }
                if (job.status !== 'running') {
                    clearInterval(batchSurfPollTimer);
                    batchSurfPollTimer = null;
                    if (btn) btn.disabled = false;
                    loadVideo36List();
                }
            }).catch(() => {});
    }, 1500);
}

function setSelectedAssetsEnabled(enabled) {
    if (isReslicingInProgress) return;
    const items = Object.values(selectedAssets).map(a => ({
        plant_name: a.plant_name,
        variant_id: a.variant_id
    }));
    if (items.length === 0) return;

    const disableBtn = document.getElementById('batchDisableBtn');
    const enableBtn = document.getElementById('batchEnableBtn');
    if (disableBtn) disableBtn.disabled = true;
    if (enableBtn) enableBtn.disabled = true;

    fetch('/api/set_assets_enabled', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ items: items, enabled: !!enabled })
    }).then(res => res.json()).then(res => {
        if (res.status === 'success') {
            selectedAssets = {};
            updateSelectedAssetsUI();
            loadAssets();
        } else {
            alert('❌ 批量更新状态失败: ' + (res.error || '未知错误'));
        }
    }).catch(err => {
        alert('网络错误: ' + err);
    }).finally(() => {
        if (disableBtn) disableBtn.disabled = false;
        if (enableBtn) enableBtn.disabled = false;
    });
}

function resliceSelectedGrayscaleAssets() {
    if (isReslicingInProgress) return;
    const grayscaleItems = Object.values(selectedAssets).filter(a => !a.true_color);
    if (grayscaleItems.length === 0) return;
    if (!confirm(`确定将选中的 ${grayscaleItems.length} 个灰度资产升级为真彩切片吗？\n（已是真彩的资产会自动跳过）`)) {
        return;
    }
    const btn = document.getElementById('batchResliceBtn');
    const origHtml = btn.innerHTML;
    btn.innerText = `⏳ 正在升级 0/${grayscaleItems.length}...`;
    btn.disabled = true;

    const targetKeys = grayscaleItems.map(item => `${item.plant_name}__${item.variant_id}`);
    setReslicingState(true, targetKeys);

    fetch('/api/reslice_batch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ items: grayscaleItems })
    }).then(res => res.json()).then(res => {
        if (res.status === 'success') {
            alert(`🎉 升级完成！成功: ${res.succeeded} 个，失败: ${res.failed} 个。`);
            window.location.reload();
        } else {
            alert('❌ 批量升级失败: ' + (res.error || ''));
            setReslicingState(false);
        }
    }).catch(err => {
        alert('网络错误: ' + err);
        setReslicingState(false);
    }).finally(() => {
        btn.innerHTML = origHtml;
        btn.disabled = false;
        updateSelectedAssetsUI();
    });
}

function resliceSingleAsset(plantName, variantId, titleText) {
    if (isReslicingInProgress) return;
    if (!confirm(`确定要将 [${titleText}] (Variant: ${variantId}) 升级切片为真彩模式吗？\n系统将自动匹配原始图像，保留 RGB 色彩并执行边缘去白边消隐。`)) {
        return;
    }
    const btn = document.getElementById('modalResliceAssetBtn');
    if (btn) {
        btn.innerText = '正在真彩切片...';
        btn.disabled = true;
    }
    const assetKey = `${plantName}__${variantId}`;
    setReslicingState(true, [assetKey]);

    const modalBox = document.getElementById('compositePreviewBox');
    if (modalBox && !modalBox.querySelector('.img-spinner-overlay')) {
        const overlay = document.createElement('div');
        overlay.className = 'img-spinner-overlay';
        overlay.innerHTML = `
            <div class="spinner-circle"></div>
            <span class="spinner-text">真彩升级中...</span>
        `;
        modalBox.appendChild(overlay);
    }

    fetch('/api/reslice_asset', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ plant_name: plantName, variant_id: variantId })
    }).then(res => res.json()).then(res => {
        if (res.status === 'success') {
            alert('🎉 升级成功！已转为真彩高保真切片。');
            window.location.reload();
        } else {
            alert('❌ 升级失败: ' + (res.error || '未知错误'));
            setReslicingState(false);
        }
    }).catch(err => {
        alert('网络错误: ' + err);
        setReslicingState(false);
    }).finally(() => {
        if (btn) btn.disabled = false;
    });
}

function switchLeftTab(tab) {
    currentLeftTab = tab;
    const cGal = document.getElementById('candidatesGallery');
    const tGal = document.getElementById('trashGallery');
    const cBtn = document.getElementById('tabCandidatesBtn');
    const tBtn = document.getElementById('tabTrashBtn');
    const emptyBtn = document.getElementById('emptyTrashBtn');
    const confBadge = document.getElementById('confirmedCandidateBadge');
    const subtitle = document.getElementById('leftSubtitle');

    if (tab === 'candidates') {
        cGal.style.display = 'grid';
        tGal.style.display = 'none';
        cBtn.classList.add('active');
        tBtn.classList.remove('active');
        emptyBtn.style.display = 'none';
        if (confBadge) confBadge.style.display = 'inline-flex';
        subtitle.innerText = '单击植物图片可切换【已确认】（金色高亮）；后台持久化记录，自动化脚本可精准读取处理。';
    } else {
        cGal.style.display = 'none';
        tGal.style.display = 'grid';
        cBtn.classList.remove('active');
        tBtn.classList.add('active');
        emptyBtn.style.display = 'block';
        if (confBadge) confBadge.style.display = 'none';
        subtitle.innerText = '已移入回收区的草稿，可点击恢复重新待审，或彻底抹除。';
    }
}

function loadSurfaceProfiles() {
    return fetch('/api/video36/surface/profiles')
        .then(r => r.json())
        .then(payload => {
            surfaceProfilesPayload = payload;
            const profiles = Array.isArray(payload && payload.profiles) ? payload.profiles : [];
            ['v36BatchSurfProfile', 'v36SurfProfileSelect'].forEach(selId => {
                const sel = document.getElementById(selId);
                if (!sel || profiles.length === 0) return;
                const prev = sel.value || 'botanical';
                sel.innerHTML = profiles.map(p =>
                    `<option value="${escapeHtml(p.name)}">${escapeHtml(p.name)} (${escapeHtml(p.label || p.name)})</option>`
                ).join('');
                sel.value = profiles.some(p => p.name === prev) ? prev : 'botanical';
            });
            if (v36WebglRenderer) {
                v36WebglRenderer.setProfilesMetadata(payload);
            }
        }).catch(err => console.warn('Failed loading surface profiles:', err));
}

function loadVideo36Queue() {
    return fetch('/api/video36/queue')
        .then(r => r.json())
        .then(data => {
            video36QueueData = data || { queue_ids: [], items: [], unbuilt_2d: [], unbuilt_2d_count: 0 };
            updateTopSummaryStats();
            if (currentAssetFilter === 'queue') {
                renderVideo36QueuePanel();
            }
        }).catch(err => console.error('加载 36F 队列失败:', err));
}

function renderVideo36QueuePanel() {
    const listEl = document.getElementById('v36QueueList');
    const summaryEl = document.getElementById('v36QueueSummaryText');
    const unbuiltGrid = document.getElementById('unbuilt2dGrid');
    const unbuiltCountEl = document.getElementById('unbuilt2dCountText');
    const items = Array.isArray(video36QueueData.items) ? video36QueueData.items : [];
    const unbuilt = Array.isArray(video36QueueData.unbuilt_2d) ? video36QueueData.unbuilt_2d : [];

    if (summaryEl) summaryEl.innerText = `共 ${items.length} 个队列物种`;
    if (unbuiltCountEl) unbuiltCountEl.innerText = String(unbuilt.length);

    if (listEl) {
        if (items.length === 0) {
            listEl.innerHTML = '<div class="empty-state" style="margin:12px 0;">待 36F 生产队列为空，可从下方未建 36F 2D 资产入队或在 2D 入库时勾选推送。</div>';
        } else {
            const stageTextMap = {
                queued_only: '⏳ 待 Prep',
                prep_ready: '🪞 已 Prep',
                video_ready: '🎬 待切片 Atlas',
                atlas_ready: '✅ 已生成 Atlas',
            };
            listEl.innerHTML = items.map(it => {
                const pid = escapeHtml(it.plant_id);
                const thumb = it.thumb_url ? `<img src="${escapeHtml(it.thumb_url)}" alt="${pid}" />` : '<span style="font-size:18px;">🌱</span>';
                const stageTxt = stageTextMap[it.stage] || it.stage;
                return `
                    <div class="v36-queue-card">
                        <div class="v36-queue-thumb">${thumb}</div>
                        <div style="flex:1; min-width:0;">
                            <div style="font-weight:700; font-size:13px; color:#e6edf3;">${escapeHtml(it.display_name || it.plant_id)}</div>
                            <div style="font-size:11px; color:#8b949e;">${pid} · ${escapeHtml(stageTxt)}</div>
                            <div style="display:flex; gap:6px; margin-top:6px;">
                                <button type="button" class="v36-flow-btn" onclick="openVideo36Workbench('${pid}')">🔄 36F工坊</button>
                                <button type="button" class="v36-flow-btn" onclick="removeFromV36Queue('${pid}')">✕ 移出</button>
                            </div>
                        </div>
                    </div>
                `;
            }).join('');
        }
    }

    if (unbuiltGrid) {
        if (unbuilt.length === 0) {
            unbuiltGrid.innerHTML = '<div class="empty-state" style="margin:8px 0;">所有 2D 资产均已进入 36F 生产流程</div>';
        } else {
            unbuiltGrid.innerHTML = unbuilt.map(u => {
                const pid = escapeHtml(u.plant_id);
                const thumb = u.thumb_url ? `<img src="${escapeHtml(u.thumb_url)}" alt="${pid}" />` : '<span style="font-size:18px;">🌿</span>';
                return `
                    <label class="v36-queue-card" style="cursor:pointer;">
                        <input type="checkbox" class="unbuilt-2d-chk" value="${pid}" ${u.in_queue ? 'disabled' : ''} />
                        <div class="v36-queue-thumb">${thumb}</div>
                        <div style="flex:1; min-width:0;">
                            <div style="font-weight:600; font-size:12px; color:#e6edf3;">${escapeHtml(u.display_name || u.plant_id)}</div>
                            <div style="font-size:11px; color:#8b949e;">${pid} ${u.in_queue ? '· 已在队列' : ''}</div>
                        </div>
                    </label>
                `;
            }).join('');
        }
    }
}

function toggleAllUnbuilt2d(checked) {
    document.querySelectorAll('.unbuilt-2d-chk:not(:disabled)').forEach(chk => {
        chk.checked = Boolean(checked);
    });
}

function enqueueSelectedUnbuilt2d() {
    const pids = Array.from(document.querySelectorAll('.unbuilt-2d-chk:checked:not(:disabled)')).map(el => el.value);
    if (pids.length === 0) {
        alert('请先勾选未入队的 2D 资产');
        return;
    }
    fetch('/api/video36/queue', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'add', plant_ids: pids, source: 'manual' }),
    }).then(r => r.json()).then(() => {
        loadVideo36Queue();
        loadVideo36List();
    }).catch(err => alert('加入队列失败: ' + err));
}

function removeFromV36Queue(plantId) {
    fetch('/api/video36/queue', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'remove', plant_ids: [plantId] }),
    }).then(r => r.json()).then(() => {
        loadVideo36Queue();
        loadVideo36List();
    }).catch(err => alert('移出队列失败: ' + err));
}

function runQueuePrepBatch() {
    const toast = document.getElementById('v36QueueToast');
    if (toast) toast.innerText = '⏳ 正在批量派发 Prep...';
    fetch('/api/video36/queue/prep_batch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
    }).then(r => r.json()).then(res => {
        if (toast) {
            toast.innerText = res.started_count > 0
                ? `✅ 已启动 ${res.started_count} 个 Prep 任务`
                : 'ℹ️ 队列中无待 Prep 物种';
        }
        loadVideo36Queue();
        loadVideo36List();
    }).catch(err => {
        if (toast) toast.innerText = '❌ 批量 Prep 失败: ' + err;
    });
}

function loadData() {
    Promise.all([
        fetch('/api/candidates').then(res => res.json()),
        fetch('/api/confirmed_candidates').then(res => res.json())
    ]).then(([candidates, confirmed]) => {
        confirmedCandidates = confirmed || {};
        const candList = Array.isArray(candidates) ? candidates : [];
        document.getElementById('candidateCount').innerText = candList.length;
        document.getElementById('confirmedCount').innerText = Object.keys(confirmedCandidates).length;

        const drawerBadge = document.getElementById('drawerCandidateBadge');
        if (drawerBadge) {
            drawerBadge.innerText = candList.length;
            drawerBadge.classList.toggle('has-pending', candList.length > 0);
        }
        if (!userToggledDrawer) {
            drawerIsOpen = candList.length > 0;
            applyDrawerState();
        }

        const cGal = document.getElementById('candidatesGallery');
        cGal.innerHTML = '';
        if (candList.length === 0) {
            cGal.innerHTML = '<div class="empty-state">暂无备选图，前往聊天框输入 /plant 召唤 Agent 画图</div>';
            return;
        }
        candList.forEach(img => {
            const isConfirmed = !!confirmedCandidates[img];
            const card = document.createElement('div');
            card.className = 'card' + (isConfirmed ? ' confirmed' : '');
            card.style.cursor = 'pointer';
            card.title = '单击切换【已确认】选中状态';
            const safeImg = escapeHtml(img);
            const jsImg = String(img).replace(/'/g, "\\'");
            card.innerHTML = `
                <div class="confirmed-star" style="display:${isConfirmed ? 'block' : 'none'};">★ 已确认</div>
                <div class="img-container"><img src="/tools/candidates/${encodeURIComponent(img)}" /></div>
                <div class="title">${safeImg}</div>
                <div class="action-row">
                    <button onclick="event.stopPropagation(); openModal('${jsImg}')">入库</button>
                    <button class="btn-danger" onclick="event.stopPropagation(); deleteCandidate('${jsImg}')">删除</button>
                </div>
            `;
            card.onclick = () => toggleConfirmCandidate(img, card);
            cGal.appendChild(card);
        });
    }).catch(err => console.error('加载备选图失败:', err));

    fetch('/api/trash')
        .then(res => res.json())
        .then(data => {
            const list = Array.isArray(data) ? data : [];
            document.getElementById('trashCount').innerText = list.length;
            const tGal = document.getElementById('trashGallery');
            tGal.innerHTML = '';
            if (list.length === 0) {
                tGal.innerHTML = '<div class="empty-state">项目回收区为空</div>';
                return;
            }
            list.forEach(img => {
                const card = document.createElement('div');
                card.className = 'card';
                const jsImg = String(img).replace(/'/g, "\\'");
                card.innerHTML = `
                    <div class="img-container"><img src="/tools/trash/${encodeURIComponent(img)}" /></div>
                    <div class="title">${escapeHtml(img)}</div>
                    <div class="action-row">
                        <button class="btn-restore" onclick="restoreTrash('${jsImg}')">恢复</button>
                        <button class="btn-danger" onclick="purgeTrash('${jsImg}')">彻底抹除</button>
                    </div>
                `;
                tGal.appendChild(card);
            });
        });

    loadAssets();
    loadVideo36Queue();
}

function loadVideo36List() {
    return fetch('/api/video36/list')
        .then(res => res.json())
        .then(data => {
            video36ById = {};
            video36QaCounts = (data && data.qa_counts) || { PASS: 0, WARN: 0, FAIL: 0, UNCHECKED: 0 };
            video36SurfaceCounts = (data && data.surface_counts) || { ready: 0, missing: 0 };
            const items = Array.isArray(data && data.items) ? data.items : [];
            video36Items = items;
            items.forEach(item => {
                if (item && item.plant_id) {
                    video36ById[item.plant_id] = item;
                }
            });
            updateV36QaTriageBar();
            renderAssetsGallery();
            if (activeVideo36PlantId && video36ById[activeVideo36PlantId]) {
                renderVideo36DialogContent(video36ById[activeVideo36PlantId]);
            }
        }).catch(err => console.error('加载 360° 转盘列表失败:', err));
}

function loadAssets() {
    return Promise.all([
        fetch('/api/assets').then(res => res.json()),
        fetch('/api/video36/list').then(res => res.json()).catch(() => ({ items: [] })),
    ]).then(([assets, v36Data]) => {
        allAssets = Array.isArray(assets) ? assets : [];
        video36ById = {};
        video36QaCounts = (v36Data && v36Data.qa_counts) || { PASS: 0, WARN: 0, FAIL: 0, UNCHECKED: 0 };
        video36SurfaceCounts = (v36Data && v36Data.surface_counts) || { ready: 0, missing: 0 };
        const v36Items = Array.isArray(v36Data && v36Data.items) ? v36Data.items : [];
        video36Items = v36Items;
        v36Items.forEach(item => {
            if (item && item.plant_id) video36ById[item.plant_id] = item;
        });
        const enabledCount = allAssets.filter(v => v.enabled !== false).length;
        document.getElementById('assetsTotalCount').innerText = `${enabledCount} 启用 / ${allAssets.length} 资产`;
        updateV36QaTriageBar();
        renderAssetsGallery();
        if (allAssets.some(v => v.status === 'ai_analyzing')) {
            startAiStatusPolling();
        }
    }).catch(err => console.error('加载资产失败:', err));
}

function renderVideo36FactoryGallery(aGal) {
    const filtered = getFilteredVideo36Items();
    if (filtered.length === 0) {
        aGal.innerHTML = '<div class="empty-state">当前 36F 筛选条件下无资产</div>';
        updateSelectedV36UI();
        return;
    }

    const variantByPlant = {};
    allAssets.forEach(v => {
        if (!variantByPlant[v.plant_name] || v.variant_id === '01') {
            variantByPlant[v.plant_name] = v;
        }
    });

    filtered.forEach(v36 => {
        const pid = v36.plant_id;
        const card = document.createElement('div');
        const isSelected = Boolean(selectedV36Plants[pid]);
        card.className = 'card' + (isSelected ? ' selected-asset' : '');
        card.setAttribute('data-v36-id', pid);
        card.style.cursor = 'pointer';

        const files = v36.files || {};
        let previewInner = '';
        if (v36.has_atlas && files['atlas_36.webp']) {
            previewInner = `<div class="v36-atlas-sprite" style="background-image:url('${escapeHtml(files['atlas_36.webp'])}');"></div>`;
        } else if (v36.thumb_url) {
            previewInner = `<img src="${escapeHtml(v36.thumb_url)}" alt="${escapeHtml(pid)}" />`;
        } else {
            previewInner = `<span style="font-size:24px;">🌀</span>`;
        }

        const domain = v36.asset_domain || 'botanical';
        const domainBadge = domain === 'prop'
            ? `<span class="badge-qa badge-domain-prop card-status-badge">🏮 器物</span>`
            : (domain === 'character'
                ? `<span class="badge-qa badge-domain-char card-status-badge">🧑 人物</span>`
                : '');

        let badgesHtml = '';
        if (v36.has_atlas) {
            const qaSt = v36.qa_status || 'UNCHECKED';
            const qaCls = qaSt === 'PASS' ? 'badge-qa-pass' : (qaSt === 'WARN' ? 'badge-qa-warn' : (qaSt === 'FAIL' ? 'badge-qa-fail' : 'badge-qa-unchecked'));
            const qaTxt = qaSt === 'PASS' ? '🟢 PASS' : (qaSt === 'WARN' ? '🟡 WARN' : (qaSt === 'FAIL' ? '🔴 FAIL' : '⚪ 未检'));
            const pubTxt = v36.published ? '🌐 已发布' : '📝 草稿';
            const surfCls = v36.has_surface_map ? 'badge-surf-ready' : 'badge-surf-missing';
            const surfTxt = v36.has_surface_map ? '🎨 Surface 已切' : '⚪ 待切层';
            const surfTitle = v36.has_surface_map
                ? `Profile: ${v36.surface_profile || 'botanical'} · Backend: ${v36.surface_backend || '--'}`
                : '尚未生成 Surface Map';
            const cellW = Number(v36.cell_w || 0);
            const resCls = cellW >= 440 ? 'badge-res-hd' : 'badge-res-low';
            badgesHtml = `
                <div class="v36-card-badges">
                    <span class="badge-v36">${pubTxt}</span>
                    <span class="badge-qa ${qaCls}">${qaTxt}</span>
                    <span class="badge-qa ${surfCls}" title="${escapeHtml(surfTitle)}">${surfTxt}</span>
                    ${cellW ? `<span class="badge-qa ${resCls}">${cellW}px</span>` : ''}
                </div>
            `;
        } else if (v36.has_prep) {
            badgesHtml = `<div class="v36-card-badges"><span class="badge-v36">🪞 Prep 已备图</span><span class="badge-qa badge-surf-missing">⚪ 待切片</span></div>`;
        } else {
            badgesHtml = `<div class="v36-card-badges"><span class="badge-v36">⏳ 36F 半成品</span></div>`;
        }

        const safePidArg = String(pid).replace(/'/g, '');
        const hasAlias = v36.display_name && v36.display_name !== pid;
        const titleHtml = hasAlias
            ? `${escapeHtml(v36.display_name)} <span style="font-size:11px; color:#8b949e; font-weight:normal;">(${escapeHtml(pid)})</span>`
            : escapeHtml(pid);

        const linked2d = variantByPlant[pid];
        const layerShortcut = linked2d
            ? `<button type="button" class="layer-badge-btn" onclick="event.stopPropagation(); openLayerModalByPlant('${safePidArg}')">🧩 2D图层</button>`
            : '';

        card.innerHTML = `
            ${domainBadge}
            ${v36.has_atlas ? `<input type="checkbox" class="v36-card-select-chk" ${isSelected ? 'checked' : ''} onclick="event.stopPropagation(); toggleSelectV36Plant('${safePidArg}', this.checked)" title="勾选用于批量 Surface Map 切层" />` : ''}
            <div class="img-container v36-thumb-box">${previewInner}</div>
            <div class="title" style="margin-top:2px;">${titleHtml}</div>
            <div class="subtitle">${escapeHtml(v36.plant_type || domain)} · ${v36.surface_profile ? escapeHtml(v36.surface_profile) : escapeHtml(domain)}</div>
            ${badgesHtml}
            <div style="margin-top:6px; display:flex; gap:6px; flex-wrap:wrap; justify-content:center;">
                <button type="button" class="btn-v36-open" style="margin-top:0;" onclick="event.stopPropagation(); openVideo36Workbench('${safePidArg}')">🔄 36F工坊</button>
                ${layerShortcut}
            </div>
        `;
        card.onclick = () => openVideo36Workbench(pid);
        aGal.appendChild(card);
    });
    updateSelectedV36UI();
}

function openLayerModalByPlant(plantName) {
    const v = allAssets.find(a => a.plant_name === plantName && a.variant_id === '01')
        || allAssets.find(a => a.plant_name === plantName);
    if (v) openLayerModal(v);
}

function renderAssetsGallery() {
    const aGal = document.getElementById('assetsGallery');
    if (!aGal) return;
    aGal.innerHTML = '';

    if (currentAssetFilter === 'video36') {
        renderVideo36FactoryGallery(aGal);
        updateSelectedAssetsUI();
        return;
    }
    if (currentAssetFilter === 'queue') {
        renderVideo36QueuePanel();
        updateSelectedAssetsUI();
        return;
    }

    if (allAssets.length === 0) {
        aGal.innerHTML = '<div class="empty-state">资产库为空</div>';
        updateSelectedAssetsUI();
        return;
    }

    const filteredAssets = allAssets.filter(variant => {
        const isDisabled = (variant.enabled === false);
        if (currentAssetFilter === 'enabled') return !isDisabled;
        if (currentAssetFilter === 'disabled') return isDisabled;
        return true;
    });

    if (filteredAssets.length === 0) {
        aGal.innerHTML = '<div class="empty-state">当前筛选条件下无资产</div>';
        updateSelectedAssetsUI();
        return;
    }

    filteredAssets.forEach(variant => {
        const key = `${variant.plant_name}__${variant.variant_id}`;
        const isSelected = !!selectedAssets[key];
        const isDisabled = (variant.enabled === false);
        const card = document.createElement('div');
        card.className = 'card' + (isSelected ? ' selected-asset' : '') + (isDisabled ? ' card-disabled' : '');
        card.setAttribute('data-asset-key', key);
        card.style.cursor = 'pointer';

        let imagesHtml = '';
        let colorIndex = 0;
        const fallbackColors = ['layer-red', 'layer-green', 'layer-blue'];
        variant.layers.forEach(layer => {
            let cssClass = '';
            if (layer.includes('red') || layer.includes('flower') || layer.includes('cap') || layer.includes('leaves')) {
                cssClass = 'layer-red';
            } else if (layer.includes('green') || layer.includes('stem') || layer.includes('trunk')) {
                cssClass = 'layer-green';
            } else if (layer.includes('blue') || layer.includes('accent')) {
                cssClass = 'layer-blue';
            } else {
                cssClass = fallbackColors[colorIndex % 3];
                colorIndex++;
            }
            imagesHtml += `<img src="/assets/plants/${variant.path_prefix}/${layer}" class="${cssClass}" />`;
        });

        const hasAlias = variant.display_name && variant.display_name !== variant.plant_name;
        const titleHtml = hasAlias
            ? `${escapeHtml(variant.display_name)} <span style="font-size:11px; color:#8b949e; font-weight:normal;">(${escapeHtml(variant.plant_name)})</span>`
            : escapeHtml(variant.plant_name);

        const variantDataStr = JSON.stringify(variant).replace(/"/g, '&quot;');
        const displayTitleStr = hasAlias ? `${variant.display_name} (${variant.plant_name})` : variant.plant_name;
        const isAnalyzing = (variant.status === 'ai_analyzing');
        let colorBadgeHtml = '';
        if (isAnalyzing) {
            colorBadgeHtml = `<span class="badge-grayscale card-status-badge" style="background:#f39c12; color:#fff;">🤖 AI分析中...</span>`;
        } else {
            colorBadgeHtml = variant.true_color
                ? `<span class="badge-truecolor card-status-badge">✨ 真彩</span>`
                : `<span class="badge-grayscale card-status-badge">⚪ 灰度</span>`;
        }
        const disabledBadgeHtml = isDisabled
            ? `<span class="badge-disabled card-disabled-badge">🚫 不使用</span>`
            : '';

        const v36Info = video36ById[variant.plant_name];
        const prepIouVal = v36Info && v36Info.prep_meta ? Number(v36Info.prep_meta.mirror_silhouette_iou) : null;
        let v36TagHtml = '';
        if (v36Info && v36Info.has_atlas) {
            const qaSt = v36Info.qa_status || 'UNCHECKED';
            const qaCls = qaSt === 'PASS' ? 'badge-qa-pass' : (qaSt === 'WARN' ? 'badge-qa-warn' : (qaSt === 'FAIL' ? 'badge-qa-fail' : 'badge-qa-unchecked'));
            const qaTxt = qaSt === 'PASS' ? '🟢 PASS' : (qaSt === 'WARN' ? '🟡 WARN' : (qaSt === 'FAIL' ? '🔴 FAIL' : '⚪ 未检'));
            const cellW = Number(v36Info.cell_w || 220);
            const resCls = cellW >= 440 ? 'badge-res-hd' : 'badge-res-low';
            const pubTxt = v36Info.published ? '🌐 已发布' : '📝 草稿';
            v36TagHtml = `
                <div class="v36-card-badges">
                    <span class="badge-qa ${qaCls}">${qaTxt}</span>
                    <span class="badge-qa ${resCls}">${cellW}px</span>
                    <span class="badge-v36">${pubTxt}</span>
                </div>
            `;
        } else if (v36Info && v36Info.has_prep) {
            v36TagHtml = `<span class="badge-v36" style="margin-top:4px;">🪞 Prep${prepIouVal !== null ? ' IoU ' + prepIouVal.toFixed(2) : ''}</span>`;
        } else if (v36Info && v36Info.has_video) {
            v36TagHtml = `<span class="badge-v36" style="margin-top:4px; opacity:0.75;">⏳ 36F 半成品</span>`;
        }
        const safePlantIdArg = String(variant.plant_name).replace(/'/g, '');

        card.innerHTML = `
            ${colorBadgeHtml}
            ${disabledBadgeHtml}
            <button class="card-close-btn" title="移出资产并召回原图" onclick="event.stopPropagation(); removeAsset('${safePlantIdArg}', '${escapeHtml(variant.variant_id)}', '${displayTitleStr.replace(/'/g, "\\'")}')">&times;</button>
            <div class="img-container">${imagesHtml}</div>
            <div class="title" style="margin-top:2px;">${titleHtml}</div>
            <div class="subtitle" style="margin-top:2px;">Variant: ${escapeHtml(variant.variant_id)}</div>
            ${v36TagHtml}
            <div style="margin-top:6px; display:flex; flex-direction:column; align-items:center; gap:4px;">
                <span class="layer-badge-btn" onclick="event.stopPropagation(); openLayerModal(${variantDataStr})">
                    🧩 ${variant.layers.length} 个独立图层 ↗
                </span>
                <button type="button" class="btn-v36-open" onclick="event.stopPropagation(); openVideo36Workbench('${safePlantIdArg}')">
                    🔄 36F工坊
                </button>
            </div>
        `;
        card.onclick = () => {
            if (isAnalyzing) openLayerModal(variant);
            else toggleSelectAssetCard(variant.plant_name, variant.variant_id, !!variant.true_color, displayTitleStr, card);
        };
        aGal.appendChild(card);
    });
    updateSelectedAssetsUI();
}

function toggleConfirmCandidate(filename, card) {
    fetch('/api/toggle_confirm_candidate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename: filename })
    }).then(res => res.json()).then(res => {
        if (res.status === 'success') {
            confirmedCandidates = res.confirmed || {};
            const isConfirmed = res.is_confirmed;
            card.classList.toggle('confirmed', Boolean(isConfirmed));
            const star = card.querySelector('.confirmed-star');
            if (star) star.style.display = isConfirmed ? 'block' : 'none';
            document.getElementById('confirmedCount').innerText = Object.keys(confirmedCandidates).length;
        } else {
            alert('切换确认状态失败: ' + (res.error || ''));
        }
    }).catch(err => alert('网络错误: ' + err));
}

function updateModalToggleEnabledBtn(variant) {
    const toggleBtn = document.getElementById('modalToggleEnabledBtn');
    if (!toggleBtn || !variant) return;
    const isDisabled = (variant.enabled === false);
    if (isDisabled) {
        toggleBtn.innerText = '✅ 恢复使用';
        toggleBtn.classList.add('is-disabled-state');
        toggleBtn.onclick = () => toggleSingleAssetEnabled(variant, true);
    } else {
        toggleBtn.innerText = '🚫 设为不使用';
        toggleBtn.classList.remove('is-disabled-state');
        toggleBtn.onclick = () => toggleSingleAssetEnabled(variant, false);
    }
}

function toggleSingleAssetEnabled(variant, nextEnabled) {
    if (!variant) return;
    const toggleBtn = document.getElementById('modalToggleEnabledBtn');
    if (toggleBtn) toggleBtn.disabled = true;
    fetch('/api/set_assets_enabled', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            items: [{ plant_name: variant.plant_name, variant_id: variant.variant_id }],
            enabled: !!nextEnabled
        })
    }).then(res => res.json()).then(res => {
        if (res.status === 'success') {
            variant.enabled = !!nextEnabled;
            if (activeModalVariant && activeModalVariant.plant_name === variant.plant_name && activeModalVariant.variant_id === variant.variant_id) {
                activeModalVariant.enabled = !!nextEnabled;
                updateModalToggleEnabledBtn(activeModalVariant);
                const hasAlias = activeModalVariant.display_name && activeModalVariant.display_name !== activeModalVariant.plant_name;
                const titleText = hasAlias ? `${activeModalVariant.display_name} (${activeModalVariant.plant_name})` : activeModalVariant.plant_name;
                const colorTag = activeModalVariant.true_color ? '✨ 真彩高保真' : '⚪ 传统灰度';
                const disabledTag = activeModalVariant.enabled === false ? ' [🚫 不使用]' : '';
                document.getElementById('layerModalTitle').innerText = `🌱 ${titleText} · Variant: ${activeModalVariant.variant_id} [${colorTag}]${disabledTag}`;
            }
            loadAssets();
        } else {
            alert('❌ 切换启用状态失败: ' + (res.error || '未知错误'));
        }
    }).catch(err => alert('网络错误: ' + err)).finally(() => {
        if (toggleBtn) toggleBtn.disabled = false;
    });
}

function openLayerModal(variant) {
    activeModalVariant = variant;
    const hasAlias = variant.display_name && variant.display_name !== variant.plant_name;
    const titleText = hasAlias ? `${variant.display_name} (${variant.plant_name})` : variant.plant_name;
    const colorTag = variant.true_color ? '✨ 真彩高保真' : '⚪ 传统灰度';
    const disabledTag = variant.enabled === false ? ' [🚫 不使用]' : '';
    document.getElementById('layerModalTitle').innerText = `🌱 ${titleText} · Variant: ${variant.variant_id} [${colorTag}]${disabledTag}`;
    document.getElementById('layerModalSubtitle').innerText = `路径: assets/plants/${variant.path_prefix} | 共 ${variant.layers.length} 个独立分层切片`;

    const resliceBtn = document.getElementById('modalResliceAssetBtn');
    if (resliceBtn) {
        if (variant.true_color) {
            resliceBtn.style.display = 'none';
        } else {
            resliceBtn.style.display = 'inline-flex';
            resliceBtn.innerHTML = '🎨 升级真彩切片';
            resliceBtn.className = 'btn-reslice';
            resliceBtn.onclick = () => resliceSingleAsset(variant.plant_name, variant.variant_id, titleText);
        }
    }

    updateModalToggleEnabledBtn(variant);
    const removeBtn = document.getElementById('modalRemoveAssetBtn');
    if (removeBtn) {
        removeBtn.onclick = () => {
            closeLayerModal();
            removeAsset(variant.plant_name, variant.variant_id, titleText);
        };
    }
    const v36ModalBtn = document.getElementById('modalOpenVideo36Btn');
    if (v36ModalBtn) {
        v36ModalBtn.onclick = () => {
            closeLayerModal();
            openVideo36Workbench(variant.plant_name);
        };
    }

    const compositeBox = document.getElementById('compositePreviewBox');
    compositeBox.innerHTML = '';
    const toggleList = document.getElementById('layerToggleList');
    toggleList.innerHTML = '';
    const slicesGrid = document.getElementById('layerSlicesGrid');
    slicesGrid.innerHTML = '';

    const fallbackColors = ['layer-red', 'layer-green', 'layer-blue'];
    const fallbackTags = ['tag-red', 'tag-green', 'tag-blue'];
    const fallbackLabels = ['红通道', '绿通道', '蓝通道'];
    modalLayerFilters = variant.layers.map(() => ({ visible: true, hue: 0, sat: 100, bri: 100 }));

    variant.layers.forEach((layer, idx) => {
        let cssClass = fallbackColors[idx % 3];
        let tagClass = fallbackTags[idx % 3];
        let label = fallbackLabels[idx % 3];
        if (layer.includes('red') || layer.includes('flower') || layer.includes('cap') || layer.includes('leaves')) {
            cssClass = 'layer-red'; tagClass = 'tag-red'; label = '红通道';
        } else if (layer.includes('green') || layer.includes('stem') || layer.includes('trunk')) {
            cssClass = 'layer-green'; tagClass = 'tag-green'; label = '绿通道';
        } else if (layer.includes('blue') || layer.includes('accent')) {
            cssClass = 'layer-blue'; tagClass = 'tag-blue'; label = '蓝通道';
        }

        const layerImgSrc = `/assets/plants/${variant.path_prefix}/${layer}`;
        const compImg = document.createElement('img');
        compImg.src = layerImgSrc;
        compImg.className = cssClass;
        compImg.id = `comp-layer-${idx}`;
        compositeBox.appendChild(compImg);

        const ctrlCard = document.createElement('div');
        ctrlCard.className = 'layer-control-card';
        ctrlCard.innerHTML = `
            <div class="layer-control-header">
                <label style="display:flex; align-items:center; gap:8px; cursor:pointer;">
                    <input type="checkbox" checked id="layer-vis-${idx}" onchange="toggleLayerVisibility(${idx}, this.checked)" />
                    <span class="slice-tag ${tagClass}">${escapeHtml(layer)}</span>
                    <span style="color:#c9d1d9; font-size:12px; font-weight:600;">${label}</span>
                </label>
                <button class="btn-reset-filter" onclick="resetSingleLayerFilter(${idx})">↺ 重置</button>
            </div>
            <div class="slider-row"><label>色相偏移</label><input type="range" min="0" max="360" value="0" step="5" id="slider-hue-${idx}" oninput="setLayerFilterValue(${idx}, 'hue', this.value, 'val-hue-${idx}')" /><span class="slider-val" id="val-hue-${idx}">0°</span></div>
            <div class="slider-row"><label>饱和度</label><input type="range" min="0" max="200" value="100" step="5" id="slider-sat-${idx}" oninput="setLayerFilterValue(${idx}, 'sat', this.value, 'val-sat-${idx}')" /><span class="slider-val" id="val-sat-${idx}">100%</span></div>
            <div class="slider-row"><label>明度</label><input type="range" min="50" max="150" value="100" step="5" id="slider-bri-${idx}" oninput="setLayerFilterValue(${idx}, 'bri', this.value, 'val-bri-${idx}')" /><span class="slider-val" id="val-bri-${idx}">100%</span></div>
        `;
        toggleList.appendChild(ctrlCard);

        const sliceCard = document.createElement('div');
        sliceCard.className = 'slice-card';
        sliceCard.innerHTML = `
            <div class="slice-img-wrap"><img src="${layerImgSrc}" /></div>
            <div style="font-size:11px; font-weight:bold; color:#c9d1d9; word-break:break-all; text-align:center;">${escapeHtml(layer)}</div>
            <span class="slice-tag ${tagClass}">${label}</span>
            <a href="${layerImgSrc}" target="_blank" style="color:#58a6ff; font-size:11px; text-decoration:none; margin-top:2px;">🔗 查看原图</a>
        `;
        slicesGrid.appendChild(sliceCard);
    });

    updateCombinedCssBox();
    renderAiAnalysisCard(variant);
    document.getElementById('layerModal').style.display = 'flex';
}

function renderAiAnalysisCard(variant) {
    const container = document.getElementById('layerAiAnalysisCard');
    if (!container) return;
    if (!variant) { container.innerHTML = ''; return; }
    let fpBlock = '';
    if (variant.root_width) {
        const rw = variant.root_width;
        const ratioStr = variant.root_ratio ? `${(variant.root_ratio * 100).toFixed(1)}%` : (variant.width ? `${(rw / variant.width * 100).toFixed(1)}%` : '');
        const ellStr = variant.ground_ellipse ? `${variant.ground_ellipse[0]} × ${variant.ground_ellipse[1]} px` : `${rw} × ${Math.round(rw * 0.55)} px`;
        fpBlock = `
            <div style="margin-top:10px; background:#0d1117; padding:8px 10px; border-radius:6px; border:1px solid #21262d;">
                <div style="display:flex; justify-content:space-between;"><span style="color:#8b949e; font-size:11px;">🌱 根部占地宽度:</span><span style="color:#d29922; font-weight:bold; font-size:12px;">${rw}px ${ratioStr ? `(${ratioStr})` : ''}</span></div>
                <div style="display:flex; justify-content:space-between; margin-top:4px;"><span style="color:#8b949e; font-size:11px;">🪐 2.5D 地表椭圆投影:</span><span style="color:#7ee787; font-size:11px; font-family:monospace;">${ellStr}</span></div>
            </div>
        `;
    }
    if (variant.status === 'ai_analyzing') {
        container.innerHTML = `<div style="background:#161b22; border:1px solid #f39c12; border-radius:8px; padding:12px 14px;"><span class="spinner-mini"></span> 🤖 植物生物学 AI 分析中...${fpBlock}</div>`;
    } else if (variant.ai_analysis && variant.ai_analysis.status === 'success') {
        const ai = variant.ai_analysis;
        const gameH = ai.suggested_game_height_px ? `${ai.suggested_game_height_px[0]}~${ai.suggested_game_height_px[1]} px` : '--';
        container.innerHTML = `
            <div style="background:#161b22; border:1px solid #30363d; border-radius:8px; padding:12px 14px; font-size:12px;">
                <div style="color:#58a6ff; font-weight:700;">🌿 ${escapeHtml(ai.zh_name || variant.display_name || '')} <span style="color:#8b949e; font-weight:400;">${escapeHtml(ai.scientific_name || '')}</span></div>
                <div style="margin-top:6px; color:#c9d1d9;">类型: ${escapeHtml(ai.plant_type || '--')} · 高度映射: ${gameH}</div>
                <div style="margin-top:6px; color:#8b949e;">${escapeHtml(ai.brief || '')}</div>
                ${fpBlock}
            </div>
        `;
    } else {
        container.innerHTML = `<div style="background:#161b22; border:1px solid #21262d; border-radius:8px; padding:10px 14px; color:#8b949e; font-size:12px;">ℹ️ 暂无生物学 AI 测算数据 ${fpBlock}</div>`;
    }
}

let aiPollingTimer = null;
function startAiStatusPolling() {
    if (aiPollingTimer) return;
    aiPollingTimer = setInterval(() => {
        fetch('/api/assets').then(r => r.json()).then(assets => {
            const stillAnalyzing = Array.isArray(assets) && assets.some(v => v.status === 'ai_analyzing');
            if (!stillAnalyzing) {
                clearInterval(aiPollingTimer);
                aiPollingTimer = null;
                loadAssets();
            }
        }).catch(() => {});
    }, 2500);
}

function toggleLayerVisibility(idx, isChecked) { modalLayerFilters[idx].visible = isChecked; applyLayerFilters(idx); }
function setLayerFilterValue(idx, key, val, textId) {
    modalLayerFilters[idx][key] = parseInt(val, 10);
    const valEl = document.getElementById(textId);
    if (valEl) valEl.innerText = key === 'hue' ? `${val}°` : `${val}%`;
    applyLayerFilters(idx);
}
function resetSingleLayerFilter(idx) {
    modalLayerFilters[idx] = { visible: true, hue: 0, sat: 100, bri: 100 };
    ['vis', 'hue', 'sat', 'bri'].forEach(k => {
        const el = document.getElementById(k === 'vis' ? `layer-vis-${idx}` : `slider-${k}-${idx}`);
        if (!el) return;
        if (k === 'vis') el.checked = true;
        else el.value = k === 'hue' ? 0 : 100;
    });
    applyLayerFilters(idx);
}
function resetAllLayerFilters() { if (modalLayerFilters) modalLayerFilters.forEach((_, idx) => resetSingleLayerFilter(idx)); }
function applyLayerFilters(idx) {
    const f = modalLayerFilters[idx];
    const img = document.getElementById(`comp-layer-${idx}`);
    if (!img) return;
    img.style.opacity = f.visible ? '1' : '0';
    const parts = [];
    if (f.hue !== 0) parts.push(`hue-rotate(${f.hue}deg)`);
    if (f.sat !== 100) parts.push(`saturate(${f.sat}%)`);
    if (f.bri !== 100) parts.push(`brightness(${f.bri}%)`);
    img.style.filter = parts.length > 0 ? parts.join(' ') : 'none';
    updateCombinedCssBox();
}
function updateCombinedCssBox() {
    if (!activeModalVariant) return;
    const cssBox = document.getElementById('combinedCssCode');
    if (!cssBox) return;
    const rules = [];
    activeModalVariant.layers.forEach((layer, idx) => {
        const f = modalLayerFilters[idx];
        const parts = [];
        if (f.hue !== 0) parts.push(`hue-rotate(${f.hue}deg)`);
        if (f.sat !== 100) parts.push(`saturate(${f.sat}%)`);
        if (f.bri !== 100) parts.push(`brightness(${f.bri}%)`);
        if (!f.visible) parts.push('opacity(0)');
        if (parts.length > 0) {
            rules.push(`.plant-sprite.plant-${activeModalVariant.plant_name}-v${activeModalVariant.variant_id} .${layer.replace('.png', '')} { filter: ${parts.join(' ')}; }`);
        }
    });
    cssBox.innerText = rules.length === 0 ? '/* 当前所有通道保持原生色彩 (filter: none) */' : rules.join('\n');
}
function copyCombinedCss() {
    const cssBox = document.getElementById('combinedCssCode');
    if (!cssBox || !navigator.clipboard) return;
    navigator.clipboard.writeText(cssBox.innerText);
}
function closeLayerModal() { document.getElementById('layerModal').style.display = 'none'; }

document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') {
        closeLayerModal();
        document.getElementById('processModal').style.display = 'none';
    }
});

function openModal(filename) {
    document.getElementById('candidateFilename').value = filename;
    document.getElementById('plantNameInput').value = '';
    document.getElementById('plantTitleInput').value = '';
    const qChk = document.getElementById('queueVideo36Chk');
    const pChk = document.getElementById('autoPrepVideo36Chk');
    if (qChk) qChk.checked = true;
    if (pChk) pChk.checked = false;
    const spinnerOverlay = document.getElementById('processModalSpinner');
    if (spinnerOverlay) spinnerOverlay.style.display = 'none';
    document.getElementById('processModal').style.display = 'flex';
    document.getElementById('plantNameInput').focus();
}

function removeAsset(plantName, variantId, displayName) {
    if (confirm(`确定要移出资产 [${displayName}] 并召回原图到待审区吗？`)) {
        fetch('/api/remove_asset', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ plant_name: plantName, variant_id: variantId })
        }).then(r => r.json()).then(res => {
            if (res.status === 'success') loadData();
            else alert('移出资产失败: ' + (res.error || ''));
        }).catch(err => alert('网络错误: ' + err));
    }
}
function deleteCandidate(filename) {
    fetch('/api/delete_candidate', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename })
    }).then(r => r.json()).then(res => { if (res.status === 'success') loadData(); });
}
function restoreTrash(filename) {
    fetch('/api/restore_trash', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename })
    }).then(r => r.json()).then(res => { if (res.status === 'success') loadData(); });
}
function purgeTrash(filename) {
    fetch('/api/purge_trash', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename })
    }).then(r => r.json()).then(res => { if (res.status === 'success') loadData(); });
}
function purgeAllTrash() {
    fetch('/api/purge_trash', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ all: true })
    }).then(r => r.json()).then(res => { if (res.status === 'success') loadData(); });
}

document.getElementById('cancelBtn').onclick = () => { document.getElementById('processModal').style.display = 'none'; };
document.getElementById('plantNameInput').addEventListener('keypress', e => { if (e.key === 'Enter') document.getElementById('confirmBtn').click(); });
document.getElementById('plantTitleInput').addEventListener('keypress', e => { if (e.key === 'Enter') document.getElementById('confirmBtn').click(); });

document.getElementById('confirmBtn').onclick = () => {
    const name = document.getElementById('plantNameInput').value.trim();
    const displayName = document.getElementById('plantTitleInput').value.trim();
    const filename = document.getElementById('candidateFilename').value;
    const queueVideo36 = Boolean(document.getElementById('queueVideo36Chk')?.checked);
    const autoPrepVideo36 = Boolean(document.getElementById('autoPrepVideo36Chk')?.checked);
    if (!name) return alert('请输入植物英文代号');

    document.getElementById('processModal').style.display = 'none';
    fetch('/api/process', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            name: name,
            display_name: displayName,
            filename: filename,
            queue_video36: queueVideo36,
            auto_prep_video36: autoPrepVideo36,
        }),
    }).then(res => res.json()).then(res => {
        if (res.status === 'success') {
            loadData();
            loadVideo36Queue();
            startAiStatusPolling();
        } else {
            alert('处理失败: ' + (res.error || ''));
        }
    }).catch(err => alert('网络错误: ' + err));
};

/* =========================================================================
 * 360° Turntable & Lossless Oklab Surface Workbench
 * ========================================================================= */
let activeVideo36PlantId = null;
let v36PreviewMode = 'turntable';
let v36CanvasBgMode = 'olive';
let v36AtlasImage = null;
let v36CurrentMeta = null;
let v36AngleDeg = 0;
let v36AutoSpin = true;
let v36SpinTimer = null;
let v36JobPollTimer = null;
let v36CurrentJobId = null;

let v36WebglRenderer = null;
let v36ChannelMode = 'albedo'; // albedo | oklab | mat | slot | trans | glow
let v36LoadedTextureKey = '';
let v36AnimFrameId = null;
let v36OklabState = {
    dyeMode: 0,
    slotColors: ['#ffffff', '#ffffff', '#ffffff', '#ffffff', '#ffffff', '#ffffff', '#ffffff', '#ffffff'],
    slotStrengths: [0, 0, 0, 0, 0, 0, 0, 0],
    soulGlowIntensity: 0.0,
    soulGlowColor: '#ffe094',
};

let _v36SupportsDisplayTransition;
function v36CanTransitionDisplay() {
    if (_v36SupportsDisplayTransition !== undefined) return _v36SupportsDisplayTransition;
    if (!window.CSS || !window.CSS.supports || !window.CSS.supports('transition-behavior', 'allow-discrete') || !document.body) {
        return false;
    }
    const probe = document.createElement('div');
    probe.style.cssText = 'transition: display 1s allow-discrete !important; display: block;';
    document.body.appendChild(probe);
    getComputedStyle(probe).display;
    probe.style.display = 'none';
    _v36SupportsDisplayTransition = getComputedStyle(probe).display === 'block';
    probe.remove();
    return _v36SupportsDisplayTransition;
}
function v36SupportsTopLayerExit() {
    return Boolean(window.CSS && window.CSS.supports && window.CSS.supports('overlay', 'auto') && v36CanTransitionDisplay());
}
async function closeTopLayerDialog(dialogEl) {
    if (!dialogEl || !dialogEl.open) return;
    if (!v36SupportsTopLayerExit()) {
        dialogEl.setAttribute('data-closing', '');
        const animations = dialogEl.getAnimations ? dialogEl.getAnimations({ subtree: true }) : [];
        if (animations.length > 0) {
            await Promise.race([
                Promise.allSettled(animations.map(a => a.finished)),
                new Promise(r => setTimeout(r, 1500)),
            ]);
        }
        if (!dialogEl.hasAttribute('data-closing')) return;
        dialogEl.removeAttribute('data-closing');
    }
    dialogEl.close();
}

const v36DialogEl = document.getElementById('video36Dialog');
if (v36DialogEl) {
    if (!('closedBy' in HTMLDialogElement.prototype)) {
        const isOutsideDialog = (e, dlg) => {
            const r = dlg.getBoundingClientRect();
            return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
        };
        let pressedOutside = false;
        v36DialogEl.addEventListener('pointerdown', e => { pressedOutside = isOutsideDialog(e, v36DialogEl); });
        v36DialogEl.addEventListener('pointerup', e => {
            if (pressedOutside && isOutsideDialog(e, v36DialogEl)) closeTopLayerDialog(v36DialogEl);
        });
    }
    v36DialogEl.addEventListener('cancel', e => {
        if (e.cancelable) {
            e.preventDefault();
            closeTopLayerDialog(v36DialogEl);
        }
    });
    v36DialogEl.addEventListener('close', () => {
        v36DialogEl.returnValue = '';
        stopVideo36SpinTimer();
        stopVideo36JobPoll();
        stopWebglGlowLoop();
    });
}
const v36CloseBtn = document.getElementById('v36CloseBtn');
if (v36CloseBtn && v36DialogEl) {
    v36CloseBtn.addEventListener('click', () => closeTopLayerDialog(v36DialogEl));
}

function ensureWebglRenderer() {
    if (v36WebglRenderer) return v36WebglRenderer;
    const glCanvas = document.getElementById('v36GlCanvas');
    if (glCanvas && typeof window.SurfaceWebGLRenderer === 'function') {
        v36WebglRenderer = new window.SurfaceWebGLRenderer(glCanvas);
        if (surfaceProfilesPayload) {
            v36WebglRenderer.setProfilesMetadata(surfaceProfilesPayload);
        }
    }
    return v36WebglRenderer;
}

function stopWebglGlowLoop() {
    if (v36AnimFrameId !== null) {
        cancelAnimationFrame(v36AnimFrameId);
        v36AnimFrameId = null;
    }
}

function syncWebglGlowLoop() {
    stopWebglGlowLoop();
    const reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (reduceMotion) return;
    if (!v36DialogEl || !v36DialogEl.open || v36PreviewMode !== 'turntable') return;
    if (v36ChannelMode !== 'oklab' || v36OklabState.soulGlowIntensity <= 0.001) return;
    const step = (nowMs) => {
        drawVideo36Frame(nowMs * 0.001);
        v36AnimFrameId = requestAnimationFrame(step);
    };
    v36AnimFrameId = requestAnimationFrame(step);
}

function stopVideo36SpinTimer() {
    if (v36SpinTimer) { clearInterval(v36SpinTimer); v36SpinTimer = null; }
}
function startVideo36SpinTimer() {
    stopVideo36SpinTimer();
    if (!v36AutoSpin || v36PreviewMode !== 'turntable') return;
    v36SpinTimer = setInterval(() => {
        v36AngleDeg = (v36AngleDeg + 10) % 360;
        const slider = document.getElementById('v36AngleSlider');
        if (slider) slider.value = String(v36AngleDeg);
        drawVideo36Frame();
    }, 130);
}
function stopVideo36JobPoll() {
    if (v36JobPollTimer) { clearInterval(v36JobPollTimer); v36JobPollTimer = null; }
}

function setVideo36CanvasBg(mode) {
    v36CanvasBgMode = (mode === 'light') ? 'light' : 'olive';
    document.documentElement.style.setProperty(
        '--studio-preview-bg',
        v36CanvasBgMode === 'olive' ? '#6D674E' : '#e6e4dc'
    );
    document.querySelectorAll('.v36-canvas-bg-toggle .v36-bg-pill').forEach(btn => {
        btn.classList.toggle('active', btn.getAttribute('data-bg') === v36CanvasBgMode);
    });
    const stack = document.getElementById('v36CanvasStack');
    if (stack) stack.style.background = v36CanvasBgMode === 'olive' ? '#6D674E' : '#e6e4dc';
    drawVideo36Frame();
}

function getChannelModeIndex(modeName) {
    return { albedo: 0, oklab: 1, mat: 2, slot: 3, trans: 4, glow: 5 }[modeName] || 0;
}

function setSurfaceChannelMode(modeName) {
    v36ChannelMode = modeName || 'albedo';
    document.querySelectorAll('#v36ChannelBar .v36-ch-btn').forEach(btn => {
        btn.classList.toggle('active', btn.getAttribute('data-channel') === v36ChannelMode);
    });
    drawVideo36Frame();
    syncWebglGlowLoop();
}

function pushOklabUniformsToWebgl() {
    const renderer = ensureWebglRenderer();
    if (!renderer || !renderer.isSupported()) return;
    const hexFn = window.surfaceHexToRgb01 || (() => [1, 1, 1]);
    const slotColors = v36OklabState.slotColors.map((hex, i) => {
        const rgb = hexFn(hex);
        return [rgb[0], rgb[1], rgb[2], Number(v36OklabState.slotStrengths[i] || 0)];
    });
    const slotModes = Array.from({ length: 8 }, () => Number(v36OklabState.dyeMode || 0));
    const bgHex = v36CanvasBgMode === 'olive' ? '#6D674E' : '#e6e4dc';
    renderer.setState({
        channelMode: getChannelModeIndex(v36ChannelMode),
        slotColors: slotColors,
        slotModes: slotModes,
        soulGlowIntensity: Number(v36OklabState.soulGlowIntensity || 0),
        soulGlowColor: hexFn(v36OklabState.soulGlowColor || '#ffe094'),
        bgColor: hexFn(bgHex),
    });
}

function drawVideo36Frame(timeSecOverride) {
    const canvas = document.getElementById('v36Canvas');
    const glCanvas = document.getElementById('v36GlCanvas');
    if (!canvas) return;

    const cssW = 260;
    const cssH = 260;
    const dpr = Math.min(window.devicePixelRatio || 1, 3);
    const targetW = Math.round(cssW * dpr);
    const targetH = Math.round(cssH * dpr);
    if (canvas.width !== targetW || canvas.height !== targetH) {
        canvas.width = targetW;
        canvas.height = targetH;
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';

    const frameIdx = Math.round(v36AngleDeg / 10) % 36;
    const readout = document.getElementById('v36AngleReadout');
    if (readout) {
        readout.innerText = `F${String(frameIdx).padStart(2, '0')} ${String(frameIdx * 10).padStart(3, '0')}°`;
    }

    const renderer = ensureWebglRenderer();
    let webglRendered = false;
    if (renderer && renderer.isSupported() && renderer.hasAlbedo) {
        if (glCanvas) glCanvas.style.display = 'block';
        pushOklabUniformsToWebgl();
        renderer.setState({ frameIdx: frameIdx });
        const tSec = typeof timeSecOverride === 'number' ? timeSecOverride : (performance.now() * 0.001);
        webglRendered = renderer.render(tSec);
    } else if (glCanvas) {
        glCanvas.style.display = 'none';
    }

    ctx.clearRect(0, 0, cssW, cssH);
    if (!webglRendered) {
        ctx.fillStyle = v36CanvasBgMode === 'olive' ? '#6D674E' : '#e6e4dc';
        ctx.fillRect(0, 0, cssW, cssH);
        if (!v36AtlasImage || !v36AtlasImage.complete || v36AtlasImage.naturalWidth <= 0) {
            ctx.fillStyle = v36CanvasBgMode === 'olive' ? '#f0f3f6' : '#30363d';
            ctx.font = '12px sans-serif';
            ctx.textAlign = 'center';
            ctx.fillText('尚无 36F 图集，可先运行管线生成', cssW / 2, cssH / 2);
            return;
        }
        const hf = (v36CurrentMeta && v36CurrentMeta.hframes) || 6;
        const vf = (v36CurrentMeta && v36CurrentMeta.vframes) || 6;
        const cellW = v36AtlasImage.naturalWidth / hf;
        const cellH = v36AtlasImage.naturalHeight / vf;
        const col = frameIdx % hf;
        const row = Math.floor(frameIdx / hf);
        ctx.drawImage(v36AtlasImage, col * cellW, row * cellH, cellW, cellH, 0, 0, cssW, cssH);
    }

    const showPivot = document.getElementById('v36ShowPivotChk')?.checked;
    if (showPivot && v36CurrentMeta) {
        const cellW = Number(v36CurrentMeta.cell_w || 440);
        const cellH = Number(v36CurrentMeta.cell_h || cellW);
        const anchor = v36CurrentMeta.root_anchor_px || [cellW * 0.5, cellH - 8];
        const ax = (anchor[0] / cellW) * cssW;
        const ay = (anchor[1] / cellH) * cssH;

        ctx.strokeStyle = 'rgba(165, 195, 145, 0.75)';
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(12, ay);
        ctx.lineTo(cssW - 12, ay);
        ctx.stroke();

        const rwPx = (v36CurrentMeta.root_width || 32) * (cssW / 1024);
        ctx.strokeStyle = 'rgba(130, 236, 158, 0.85)';
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.ellipse(ax, ay, Math.max(8, rwPx * 0.5), Math.max(5, rwPx * 0.36), 0, 0, Math.PI * 2);
        ctx.stroke();

        ctx.fillStyle = '#eb3232';
        ctx.beginPath();
        ctx.arc(ax, ay, 4, 0, Math.PI * 2);
        ctx.fill();
    }
}

function setVideo36PreviewMode(mode) {
    v36PreviewMode = mode || 'turntable';
    document.querySelectorAll('#v36ViewTabs .v36-tab-btn').forEach(btn => {
        btn.classList.toggle('active', btn.getAttribute('data-view') === v36PreviewMode);
    });
    const stack = document.getElementById('v36CanvasStack');
    const bgToggle = document.getElementById('v36CanvasBgToggle');
    const chBar = document.getElementById('v36ChannelBar');
    const spinCtrl = document.getElementById('v36SpinControls');
    const staticImg = document.getElementById('v36StaticImg');
    const item = video36ById[activeVideo36PlantId] || {};
    const files = item.files || {};
    const ts = Date.now();

    if (v36PreviewMode === 'turntable') {
        if (stack) stack.style.display = 'block';
        if (bgToggle) bgToggle.style.display = 'inline-flex';
        if (chBar) chBar.style.display = 'flex';
        spinCtrl.style.display = 'flex';
        staticImg.style.display = 'none';
        drawVideo36Frame();
        startVideo36SpinTimer();
        syncWebglGlowLoop();
        return;
    }
    stopVideo36SpinTimer();
    stopWebglGlowLoop();
    if (stack) stack.style.display = 'none';
    if (bgToggle) bgToggle.style.display = 'none';
    if (chBar) chBar.style.display = 'none';
    spinCtrl.style.display = 'none';
    staticImg.style.display = 'block';

    let targetUrl = '';
    if (v36PreviewMode === 'iou') {
        targetUrl = files['ref_4views_check.jpg'] || files['ref_000_vs_180_check.jpg'] || '';
    } else if (v36PreviewMode === 'sheet') {
        targetUrl = files['video_36_contact_sheet.jpg'] || '';
    } else if (v36PreviewMode === 'raw') {
        targetUrl = files['raw_preview_36.jpg'] || '';
    } else if (v36PreviewMode === 'surf_preview') {
        targetUrl = files['surface_preview_sheet.jpg'] || '';
    } else if (v36PreviewMode === 'f0_semantic') {
        targetUrl = files['f0_semantic_map.png'] || '';
    }
    if (targetUrl) {
        staticImg.src = targetUrl + '?t=' + ts;
    } else {
        staticImg.removeAttribute('src');
        staticImg.alt = '当前阶段尚未产出预览图';
    }
}

function toggleVideo36AutoSpin() {
    v36AutoSpin = !v36AutoSpin;
    const btn = document.getElementById('v36SpinPlayBtn');
    if (btn) btn.innerText = v36AutoSpin ? '⏸ 暂停' : '▶ 自动旋转';
    if (v36AutoSpin) startVideo36SpinTimer();
    else stopVideo36SpinTimer();
}
function onVideo36SliderChange(val) {
    v36AutoSpin = false;
    const btn = document.getElementById('v36SpinPlayBtn');
    if (btn) btn.innerText = '▶ 自动旋转';
    stopVideo36SpinTimer();
    v36AngleDeg = parseInt(val, 10) || 0;
    drawVideo36Frame();
}

function renderOklabSlotControls(item) {
    const listEl = document.getElementById('v36OklabSlotsList');
    if (!listEl) return;
    const profName = item.surface_profile || item.asset_domain || 'botanical';
    const profiles = (surfaceProfilesPayload && surfaceProfilesPayload.profiles) || [];
    const profObj = profiles.find(p => p.name === profName) || profiles[0] || {};
    const slotLabels = profObj.slot_labels || { '1': '主色槽位 1', '2': '花瓣/副色 2', '3': '点缀/高光 3' };
    const presentSlots = new Set((item.surface_slots_present || []).map(Number));

    const slotIdsToShow = new Set([1, 2, 3]);
    presentSlots.forEach(s => { if (s >= 1 && s <= 7) slotIdsToShow.add(s); });
    Object.keys(slotLabels).forEach(k => {
        const sid = Number(k);
        if (sid >= 1 && sid <= 7) slotIdsToShow.add(sid);
    });

    const sortedIds = Array.from(slotIdsToShow).sort((a, b) => a - b);
    listEl.innerHTML = sortedIds.map(sid => {
        const lbl = slotLabels[String(sid)] || `Slot ${sid}`;
        const isPresent = presentSlots.has(sid);
        const col = v36OklabState.slotColors[sid] || '#ffffff';
        const str = Number(v36OklabState.slotStrengths[sid] || 0);
        return `
            <div class="v36-oklab-slot-row ${isPresent ? 'is-present' : ''}">
                <span class="v36-oklab-slot-name">S${sid} ${escapeHtml(lbl)}${isPresent ? ' ●' : ''}</span>
                <input type="color" id="oklabSlotColor-${sid}" value="${escapeHtml(col)}" oninput="onOklabSlotChange(${sid})" />
                <input type="range" id="oklabSlotStrength-${sid}" min="0" max="1" step="0.05" value="${str}" oninput="onOklabSlotChange(${sid})" />
                <span class="slider-val" id="oklabSlotVal-${sid}" style="min-width:34px;">${str.toFixed(2)}</span>
            </div>
        `;
    }).join('');
}

function onOklabSlotChange(sid) {
    const colEl = document.getElementById(`oklabSlotColor-${sid}`);
    const strEl = document.getElementById(`oklabSlotStrength-${sid}`);
    const valEl = document.getElementById(`oklabSlotVal-${sid}`);
    if (colEl) v36OklabState.slotColors[sid] = colEl.value;
    if (strEl) {
        v36OklabState.slotStrengths[sid] = parseFloat(strEl.value) || 0;
        if (valEl) valEl.innerText = v36OklabState.slotStrengths[sid].toFixed(2);
    }
    if (v36ChannelMode !== 'oklab') setSurfaceChannelMode('oklab');
    else drawVideo36Frame();
}

function setOklabDyeMode(mode) {
    v36OklabState.dyeMode = Number(mode) === 1 ? 1 : 0;
    if (v36ChannelMode !== 'oklab') setSurfaceChannelMode('oklab');
    else drawVideo36Frame();
}

function onSoulGlowChange() {
    const rEl = document.getElementById('v36SoulGlowRange');
    const cEl = document.getElementById('v36SoulGlowColor');
    const vEl = document.getElementById('v36SoulGlowVal');
    if (rEl) v36OklabState.soulGlowIntensity = parseFloat(rEl.value) || 0;
    if (cEl) v36OklabState.soulGlowColor = cEl.value || '#ffe094';
    if (vEl) vEl.innerText = v36OklabState.soulGlowIntensity.toFixed(2);
    if (v36ChannelMode !== 'oklab') setSurfaceChannelMode('oklab');
    else drawVideo36Frame();
    syncWebglGlowLoop();
}

function applySurfaceMoodPreset(presetId) {
    const presets = (surfaceProfilesPayload && surfaceProfilesPayload.mood_presets) || {};
    const p = presets[presetId];
    if (!p) return;
    v36OklabState.dyeMode = Number(p.dye_mode || 0);
    v36OklabState.slotColors = Array.isArray(p.slot_colors) ? [...p.slot_colors] : v36OklabState.slotColors;
    v36OklabState.slotStrengths = Array.isArray(p.slot_strengths) ? [...p.slot_strengths] : v36OklabState.slotStrengths;
    v36OklabState.soulGlowIntensity = Number(p.soul_glow_intensity || 0);
    v36OklabState.soulGlowColor = p.soul_glow_color || '#ffe094';

    document.querySelectorAll('input[name="v36DyeMode"]').forEach(r => {
        r.checked = Number(r.value) === v36OklabState.dyeMode;
    });
    const rEl = document.getElementById('v36SoulGlowRange');
    const cEl = document.getElementById('v36SoulGlowColor');
    const vEl = document.getElementById('v36SoulGlowVal');
    if (rEl) rEl.value = String(v36OklabState.soulGlowIntensity);
    if (cEl) cEl.value = v36OklabState.soulGlowColor;
    if (vEl) vEl.innerText = v36OklabState.soulGlowIntensity.toFixed(2);

    const item = video36ById[activeVideo36PlantId] || {};
    renderOklabSlotControls(item);
    setSurfaceChannelMode('oklab');
}

function renderVideo36DialogContent(item, forceReloadTextures = false) {
    if (!item) return;
    const titleEl = document.getElementById('video36DialogTitle');
    const subEl = document.getElementById('v36Subtitle');
    titleEl.innerText = `🔄 ${item.display_name || item.plant_id} (${item.plant_id}) · 360° 转盘工坊`;
    subEl.innerText = `类型: ${item.plant_type || 'shrub'} (${item.asset_domain || 'botanical'}) | 阶段: Prep=${item.has_prep ? '✓' : '-'} · Video=${item.has_video ? '✓' : '-'} · Atlas=${item.has_atlas ? '✓' : '-'} · Surface=${item.has_surface_map ? '✓' : '-'}`;

    const prep = item.prep_meta || {};
    const atlas = item.atlas_meta || {};
    const pt = atlas.pivot_tracking || {};
    v36CurrentMeta = atlas;

    const modeSel = document.getElementById('v36ModeSelect');
    if (modeSel && prep.mode && (prep.mode === '2half' || prep.mode === '4quarter')) {
        modeSel.value = prep.mode;
    }

    const iou = prep.mirror_silhouette_iou;
    const iouText = iou !== undefined ? `${Number(iou).toFixed(4)} ${iou >= 0.78 ? '✓' : '⚠ <0.78'}` : '--';
    const iouColor = iou === undefined ? '#c9d1d9' : (iou >= 0.78 ? '#7ee787' : '#f85149');
    const spikeText = atlas.cut_spike_ratio !== undefined ? `${atlas.cut_spike_ratio}×` : '--';
    const pivotErr = pt.rx_med_err_px !== undefined ? `${pt.rx_med_err_px} / ${pt.ry_med_err_px} px` : '--';
    const anchorText = atlas.root_anchor_px ? `[${atlas.root_anchor_px[0]}, ${atlas.root_anchor_px[1]}]` : '--';
    const webpKb = atlas.webp_bytes ? `${Math.round(atlas.webp_bytes / 1024)} KB` : '--';
    const modeLabel = pt.modes ? Object.keys(pt.modes).map(k => `${k}:${pt.modes[k]}`).join(' ') : (prep.mode || '--');

    const qaBanner = document.getElementById('v36QaBanner');
    if (qaBanner) {
        const qaSt = item.qa_status || (item.has_atlas ? 'UNCHECKED' : 'NONE');
        qaBanner.className = 'v36-qa-banner' + (qaSt === 'PASS' ? ' qa-pass' : (qaSt === 'WARN' ? ' qa-warn' : (qaSt === 'FAIL' ? ' qa-fail' : '')));
        const qaCls = qaSt === 'PASS' ? 'badge-qa-pass' : (qaSt === 'WARN' ? 'badge-qa-warn' : (qaSt === 'FAIL' ? 'badge-qa-fail' : 'badge-qa-unchecked'));
        const qaLabel = qaSt === 'PASS' ? '🟢 PASS' : (qaSt === 'WARN' ? '🟡 WARN' : (qaSt === 'FAIL' ? '🔴 FAIL' : (qaSt === 'UNCHECKED' ? '⚪ 未检' : '— 无图集')));
        const recKm = item.qa_recommended_key_mode || '';
        const curKm = item.key_mode || atlas.key_mode || '--';
        const cellW = Number(item.cell_w || atlas.cell_w || 0);
        const resLabel = cellW ? `${cellW}px` : '--';
        const reasons = Array.isArray(item.qa_reasons) ? item.qa_reasons : [];
        const reasonsHtml = reasons.length > 0
            ? `<div class="v36-qa-reasons">${reasons.map(r => `<span class="v36-qa-reason-tag">${escapeHtml(r)}</span>`).join('')}</div>`
            : `<div style="font-size:11px; color:#8b949e;">${qaSt === 'PASS' ? '✅ 各项 QA 指标通过，可直接发布到花园 36F' : '尚无 QA 异常标签，点击右侧按钮可单株体检'}</div>`;
        const safePid = String(item.plant_id || '').replace(/'/g, '');
        qaBanner.innerHTML = `
            <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:6px;">
                <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
                    <span style="font-weight:600; color:#c9d1d9;">QA 门禁:</span>
                    <span class="badge-qa ${qaCls}">${qaLabel}</span>
                    <span style="font-size:11px; color:#8b949e;">分辨率: <strong style="color:${cellW >= 440 ? '#79c0ff' : '#ffa198'}">${resLabel}</strong> · 抠图: <code>${escapeHtml(curKm)}</code>${recKm ? ` · 推荐: <strong style="color:#f2cc60">${escapeHtml(recKm)}</strong>` : ''}</span>
                </div>
                <button type="button" class="v36-flow-btn" onclick="runVideo36QaAudit('${safePid}')">🔍 单株体检</button>
            </div>
            ${reasonsHtml}
        `;
    }

    const repairStateEl = document.getElementById('v36RepairStateText');
    if (repairStateEl) {
        const rev = Boolean(item.reverse_spin || atlas.reverse_spin);
        const curKm = item.key_mode || atlas.key_mode || 'pockets';
        repairStateEl.innerText = `当前: ${rev ? '逆向翻转 (reverse_spin=true)' : '默认方向 (reverse_spin=false)'} · 抠图=${curKm}`;
    }
    const repairKmSel = document.getElementById('v36RepairKeyModeSelect');
    if (repairKmSel) {
        const validModes = ['pockets', 'strict_pockets', 'border_only'];
        const preferred = validModes.includes(item.qa_recommended_key_mode)
            ? item.qa_recommended_key_mode
            : (validModes.includes(item.key_mode) ? item.key_mode : 'pockets');
        repairKmSel.value = preferred;
    }
    const flipBtn = document.getElementById('v36FlipSpinBtn');
    const resliceKmBtn = document.getElementById('v36ResliceKeyBtn');
    const canRepair = Boolean(item.has_atlas || item.has_video);
    if (flipBtn) flipBtn.disabled = !canRepair;
    if (resliceKmBtn) resliceKmBtn.disabled = !canRepair;

    document.getElementById('v36MetricsGrid').innerHTML = `
        <div class="v36-metric-card"><div class="lbl">镜像轮廓 IoU</div><div class="val" style="color:${iouColor}">${iouText}</div></div>
        <div class="v36-metric-card"><div class="lbl">最大跳变 Spike</div><div class="val">${spikeText}</div></div>
        <div class="v36-metric-card"><div class="lbl">WebP 体积</div><div class="val">${webpKb}</div></div>
        <div class="v36-metric-card"><div class="lbl">枢轴误差 (rx/ry)</div><div class="val">${pivotErr}</div></div>
        <div class="v36-metric-card"><div class="lbl">单元格锚点 (px)</div><div class="val">${anchorText}</div></div>
        <div class="v36-metric-card"><div class="lbl">定位模式</div><div class="val">${escapeHtml(modeLabel)}</div></div>
    `;

    const pubBtn = document.getElementById('v36PublishBtn');
    pubBtn.disabled = !item.has_atlas;
    if (!item.has_atlas) {
        pubBtn.innerText = '📦 尚未生成 Atlas';
        pubBtn.className = 'btn-reslice-secondary';
    } else if (item.published) {
        pubBtn.innerText = '✅ 已发布庭院 (点击下架)';
        pubBtn.className = 'btn-toggle-disabled is-disabled-state';
        pubBtn.style.padding = '6px 12px';
        pubBtn.style.borderRadius = '6px';
    } else {
        pubBtn.innerText = '🌐 发布到花园 36F';
        pubBtn.className = 'btn-reslice';
    }

    // Surface Map & Oklab panel state
    const surfBadge = document.getElementById('v36SurfaceStatusBadge');
    const surfTags = document.getElementById('v36SurfaceMetaTags');
    const surfRunBtn = document.getElementById('v36SurfRunBtn');
    const oklabWb = document.getElementById('v36OklabWorkbench');
    const surfProfSel = document.getElementById('v36SurfProfileSelect');
    if (surfProfSel && (item.surface_profile || item.asset_domain)) {
        const candidateProf = item.surface_profile || item.asset_domain;
        if (Array.from(surfProfSel.options).some(o => o.value === candidateProf)) {
            surfProfSel.value = candidateProf;
        }
    }
    if (surfRunBtn) surfRunBtn.disabled = !item.has_atlas;
    if (surfBadge) {
        if (item.has_surface_map) {
            surfBadge.className = 'badge badge-surf-ready';
            surfBadge.innerText = `🎨 已切层 (${item.surface_cell_w || 220}px)`;
        } else {
            surfBadge.className = 'badge badge-surf-missing';
            surfBadge.innerText = '⚪ 待切层';
        }
    }
    if (surfTags) {
        if (item.has_surface_map) {
            const matNames = (surfaceProfilesPayload && surfaceProfilesPayload.material_names) || {};
            const mats = (item.surface_materials_present || []).map(id => matNames[String(id)] || `M${id}`);
            const slots = (item.surface_slots_present || []).map(id => `S${id}`);
            surfTags.innerHTML = `
                <span class="v36-qa-reason-tag">Profile: ${escapeHtml(item.surface_profile || 'botanical')}</span>
                <span class="v36-qa-reason-tag">Backend: ${escapeHtml(item.surface_backend || '--')}</span>
                ${mats.length ? `<span class="v36-qa-reason-tag">材质: ${escapeHtml(mats.join(', '))}</span>` : ''}
                ${slots.length ? `<span class="v36-qa-reason-tag">槽位: ${escapeHtml(slots.join(', '))}</span>` : ''}
            `;
        } else {
            surfTags.innerHTML = '<span style="color:#8b949e;">尚未生成 `atlas_36_surf.webp`，可点击下方按钮生成。</span>';
        }
    }
    if (oklabWb) {
        oklabWb.style.display = item.has_surface_map ? 'flex' : 'none';
        if (item.has_surface_map) renderOklabSlotControls(item);
    }

    document.querySelectorAll('#v36ChannelBar .v36-ch-btn').forEach(btn => {
        const ch = btn.getAttribute('data-channel');
        btn.disabled = ch !== 'albedo' && !item.has_surface_map;
    });
    if (!item.has_surface_map && v36ChannelMode !== 'albedo') {
        v36ChannelMode = 'albedo';
        document.querySelectorAll('#v36ChannelBar .v36-ch-btn').forEach(b => b.classList.toggle('active', b.getAttribute('data-channel') === 'albedo'));
    }

    const slots = item.mp4_slots || {};
    const files = item.files || {};
    const dlFront = document.getElementById('v36DlFrontBtn');
    const dlRear = document.getElementById('v36DlRearBtn');
    if (dlFront) {
        dlFront.href = files['ref_000.png'] || '#';
        dlFront.download = `${item.plant_id}_000_front.png`;
        dlFront.style.opacity = files['ref_000.png'] ? '1' : '0.45';
        dlFront.style.pointerEvents = files['ref_000.png'] ? 'auto' : 'none';
    }
    if (dlRear) {
        dlRear.href = files['ref_180.png'] || '#';
        dlRear.download = `${item.plant_id}_180_rear.png`;
        dlRear.style.opacity = files['ref_180.png'] ? '1' : '0.45';
        dlRear.style.pointerEvents = files['ref_180.png'] ? 'auto' : 'none';
    }
    const updateSlotBadge = (lblId, txtId, ok) => {
        const lbl = document.getElementById(lblId);
        const sp = document.getElementById(txtId);
        if (sp) sp.innerText = ok ? '✓ 已上传' : '未上传';
        if (lbl) lbl.classList.toggle('is-ready', Boolean(ok));
    };
    updateSlotBadge('v36LblHalfA', 'v36SlotHalfA', slots.half_a);
    updateSlotBadge('v36LblHalfB', 'v36SlotHalfB', slots.half_b);
    updateSlotBadge('v36LblSingle360', 'v36SlotSingle360', slots.single_360);

    const atlasUrl = files['atlas_36.webp'] || '';
    const surfUrl = files['atlas_36_surf.webp'] || '';
    const texKey = `${item.plant_id}|${atlasUrl}|${surfUrl}|${atlas.surface_webp_bytes || 0}`;
    if (atlasUrl && (forceReloadTextures || v36LoadedTextureKey !== texKey)) {
        v36LoadedTextureKey = texKey;
        const ts = Date.now();
        const img = new Image();
        img.onload = () => {
            v36AtlasImage = img;
            drawVideo36Frame();
        };
        img.src = atlasUrl + '?t=' + ts;

        const renderer = ensureWebglRenderer();
        const statusLine = document.getElementById('v36WebglStatusLine');
        if (renderer && renderer.isSupported()) {
            if (statusLine) statusLine.innerText = '⏳ 正在无损加载 WebGL 纹理...';
            renderer.loadTextures(
                atlasUrl + '?t=' + ts,
                surfUrl ? (surfUrl + '?t=' + ts) : '',
                atlas.hframes || 6,
                atlas.vframes || 6
            ).then(res => {
                if (!res) return;
                if (statusLine) {
                    statusLine.innerText = res.hasSurfaceMap
                        ? `WebGL${renderer.isWebGL2 ? '2' : '1'} 无损就绪 · Surface ${renderer.surfaceSize[0]}×${renderer.surfaceSize[1]} (NEAREST)`
                        : `WebGL${renderer.isWebGL2 ? '2' : '1'} Albedo 就绪（尚未切 Surface Map）`;
                }
                drawVideo36Frame();
            });
        } else if (statusLine) {
            statusLine.innerText = 'Canvas 2D 回退模式（浏览器未开启 WebGL）';
        }
    } else if (!atlasUrl) {
        v36LoadedTextureKey = '';
        v36AtlasImage = null;
        drawVideo36Frame();
    }

    if (item.active_job) {
        renderVideo36JobStatus(item.active_job);
        if (item.active_job.status === 'running') {
            startVideo36JobPoll(item.active_job.job_id);
        }
    }
    setVideo36PreviewMode(v36PreviewMode);
}

function renderVideo36JobStatus(job) {
    const stEl = document.getElementById('v36JobStatusText');
    const logEl = document.getElementById('v36LogBox');
    if (stEl) {
        const map = { running: '⏳ 运行中...', succeeded: '✅ 已完成', failed: '❌ 失败' };
        stEl.innerText = `${map[job.status] || job.status} (${job.stages} / ${job.mode})`;
        stEl.style.color = job.status === 'succeeded' ? '#7ee787' : (job.status === 'failed' ? '#f85149' : '#f2cc60');
    }
    if (logEl && Array.isArray(job.log_tail)) {
        logEl.innerText = job.log_tail.join('\n') || '(无日志输出)';
        logEl.scrollTop = logEl.scrollHeight;
    }
}

function startVideo36JobPoll(jobId, reloadTexturesOnDone = false) {
    stopVideo36JobPoll();
    v36CurrentJobId = jobId;
    v36JobPollTimer = setInterval(() => {
        fetch(`/api/video36/jobs/${encodeURIComponent(jobId)}`)
            .then(r => r.json())
            .then(job => {
                renderVideo36JobStatus(job);
                if (job.status !== 'running') {
                    stopVideo36JobPoll();
                    if (reloadTexturesOnDone) v36LoadedTextureKey = '';
                    loadVideo36List();
                }
            }).catch(() => {});
    }, 1500);
}

function openVideo36Workbench(plantId) {
    activeVideo36PlantId = plantId;
    v36LoadedTextureKey = '';
    v36AngleDeg = 0;
    v36AutoSpin = true;
    v36ChannelMode = 'albedo';
    const btn = document.getElementById('v36SpinPlayBtn');
    if (btn) btn.innerText = '⏸ 暂停';
    const stEl = document.getElementById('v36JobStatusText');
    if (stEl) {
        stEl.innerText = '空闲';
        stEl.style.color = '#c9d1d9';
    }
    document.getElementById('v36LogBox').innerText = '就绪，请选择操作...';

    const assetFallback = allAssets.find(a => a.plant_name === plantId);
    const item = video36ById[plantId] || {
        plant_id: plantId,
        display_name: (assetFallback && assetFallback.display_name) || plantId,
        plant_type: (assetFallback && assetFallback.ai_analysis && assetFallback.ai_analysis.plant_type) || 'shrub',
        asset_domain: 'botanical',
        has_prep: false,
        has_video: false,
        has_atlas: false,
        has_surface_map: false,
        published: false,
        files: {},
    };
    renderVideo36DialogContent(item, true);
    loadVideo36List();
    if (v36DialogEl && !v36DialogEl.open) {
        v36DialogEl.removeAttribute('data-closing');
        v36DialogEl.showModal();
    }
    startVideo36SpinTimer();
}

function runSingleSurfaceMap() {
    if (!activeVideo36PlantId) return;
    const backend = document.getElementById('v36SurfBackendSelect')?.value || 'gemini_flow';
    const profile = document.getElementById('v36SurfProfileSelect')?.value || 'botanical';
    const forceRefresh = Boolean(document.getElementById('v36SurfForceChk')?.checked);
    fetch('/api/video36/surface/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            plant_id: activeVideo36PlantId,
            backend: backend,
            profile: profile,
            force_refresh: forceRefresh,
        }),
    }).then(res => res.json().then(body => ({ ok: res.ok, body }))).then(({ ok, body }) => {
        if (!ok) {
            alert('Surface Map 切层启动失败: ' + (body.error || '未知错误'));
            return;
        }
        renderVideo36JobStatus({
            status: 'running',
            stages: `surface:${backend}:${profile}`,
            mode: backend,
            log_tail: [`$ ${body.cmd_summary || ''}`],
        });
        startVideo36JobPoll(body.job_id, true);
    }).catch(err => alert('网络错误: ' + err));
}

function runVideo36Stage(stages) {
    if (!activeVideo36PlantId) return;
    const mode = document.getElementById('v36ModeSelect').value;
    const keyMode = document.getElementById('v36KeyModeSelect').value;
    const mirror270 = document.getElementById('v36Mirror270Chk').checked;
    const force = document.getElementById('v36ForceChk').checked;

    fetch('/api/video36/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            plant_id: activeVideo36PlantId,
            stages: stages,
            mode: mode,
            key_mode: keyMode,
            mirror_q0_for_270: mirror270,
            force: force,
        }),
    }).then(res => res.json().then(body => ({ ok: res.ok, body }))).then(({ ok, body }) => {
        if (!ok) {
            alert('启动失败: ' + (body.error || '未知错误'));
            return;
        }
        renderVideo36JobStatus(body);
        startVideo36JobPoll(body.job_id, true);
    }).catch(err => alert('网络错误: ' + err));
}

function copyFlowPrompt(slot) {
    if (!activeVideo36PlantId) return;
    const item = video36ById[activeVideo36PlantId];
    const prompts = (item && item.flow_prompts) || {};
    const txt = prompts[slot];
    if (!txt) {
        alert('请先运行 Stage 1 Prep 生成首尾图与专属提示词！');
        return;
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(txt).then(() => {
            const stEl = document.getElementById('v36JobStatusText');
            if (stEl) {
                stEl.innerText = `📋 已复制 ${slot} 提示词`;
                stEl.style.color = '#7ee787';
            }
        }).catch(() => prompt('请手动复制提示词:', txt));
    } else {
        prompt('请手动复制提示词:', txt);
    }
}

function uploadVideo36Mp4(slot, inputEl) {
    if (!activeVideo36PlantId || !inputEl || !inputEl.files || !inputEl.files[0]) return;
    const file = inputEl.files[0];
    const autoAtlas = document.getElementById('v36AutoAtlasChk')?.checked ? '1' : '0';
    const keyMode = document.getElementById('v36KeyModeSelect')?.value || 'auto';
    const url = `/api/video36/upload_mp4?plant_id=${encodeURIComponent(activeVideo36PlantId)}&slot=${encodeURIComponent(slot)}&auto_atlas=${autoAtlas}&key_mode=${encodeURIComponent(keyMode)}`;
    fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'video/mp4' },
        body: file,
    }).then(res => res.json().then(body => ({ ok: res.ok, body }))).then(({ ok, body }) => {
        inputEl.value = '';
        if (!ok) {
            alert('上传 MP4 失败: ' + (body.error || '未知错误'));
            return;
        }
        loadVideo36List();
        if (body.auto_job && body.auto_job.job_id) {
            renderVideo36JobStatus(body.auto_job);
            startVideo36JobPoll(body.auto_job.job_id, true);
        } else {
            const stEl = document.getElementById('v36JobStatusText');
            if (stEl) {
                stEl.innerText = body.ready_for_atlas
                    ? `✅ ${slot} 上传完成，已满足 Atlas 切片条件`
                    : `✅ ${slot} 上传完成，等待另一段配对 MP4`;
                stEl.style.color = '#7ee787';
            }
        }
    }).catch(err => {
        inputEl.value = '';
        alert('上传失败: ' + err);
    });
}

function _submitVideo36Reslice(payload) {
    fetch('/api/video36/reslice', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
    }).then(res => res.json().then(body => ({ ok: res.ok, body }))).then(({ ok, body }) => {
        if (!ok) {
            alert('本地重切启动失败: ' + (body.error || '未知错误'));
            return;
        }
        renderVideo36JobStatus(body);
        startVideo36JobPoll(body.job_id, true);
    }).catch(err => alert('网络错误: ' + err));
}

function resliceVideo36FlipSpin() {
    if (!activeVideo36PlantId) return;
    _submitVideo36Reslice({
        plant_id: activeVideo36PlantId,
        toggle_reverse: true,
        sampling: 'linear',
    });
}

function resliceVideo36KeyMode() {
    if (!activeVideo36PlantId) return;
    const item = video36ById[activeVideo36PlantId] || {};
    const sel = document.getElementById('v36RepairKeyModeSelect');
    const selectedKeyMode = (sel && sel.value) || 'pockets';
    const currentReverse = Boolean(item.reverse_spin || (item.atlas_meta && item.atlas_meta.reverse_spin));
    _submitVideo36Reslice({
        plant_id: activeVideo36PlantId,
        key_mode: selectedKeyMode,
        reverse_spin: currentReverse,
        sampling: 'linear',
    });
}

function toggleVideo36Publish() {
    if (!activeVideo36PlantId) return;
    const item = video36ById[activeVideo36PlantId];
    if (!item || !item.has_atlas) return;
    const nextPublished = !item.published;
    if (nextPublished) {
        const cellW = Number(item.cell_w || (item.atlas_meta && item.atlas_meta.cell_w) || 0);
        const isFail = item.qa_status === 'FAIL';
        const isLowRes = cellW > 0 && cellW < 440;
        if (isFail || isLowRes) {
            const reasonList = [];
            if (isFail) reasonList.push('QA 状态为 🔴 FAIL (' + ((item.qa_reasons || []).join(', ') || '未达标') + ')');
            if (isLowRes) reasonList.push(`分辨率仅为 ${cellW}px (< 440px)`);
            if (!confirm(`⚠️ 质量预警：${item.plant_id} 存在以下问题：\n- ${reasonList.join('\n- ')}\n\n确定仍要强行发布到花园 36F 吗？`)) {
                return;
            }
        }
    }
    fetch('/api/video36/publish', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ plant_id: activeVideo36PlantId, published: nextPublished }),
    }).then(r => r.json()).then(res => {
        if (res.status === 'success') loadVideo36List();
        else alert('切换发布状态失败: ' + (res.error || ''));
    }).catch(err => alert('网络错误: ' + err));
}

// Initial bootstrap
setVideo36CanvasBg('olive');
updateV36QaTriageBar();
loadSurfaceProfiles();
loadData();
