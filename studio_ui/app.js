let state = { running: false, cfg: {}, rules: {}, devices: [], hw: {}, feed: [] };

  // Build 24 VU bars cleanly
  const vuRow = document.getElementById('vu-row');
  for (let i = 0; i < 24; i++) {
    const s = document.createElement('div');
    s.className = 'vu-seg';
    s.id = 'vu-' + i;
    vuRow.appendChild(s);
  }

  function renderKbdSequence(container, labels) {
    if (!container) return;
    const nodes = [];
    labels.forEach((lbl, idx) => {
      if (idx > 0) {
        const sep = document.createElement('span');
        sep.style.color = 'var(--text-muted)';
        sep.textContent = '+';
        nodes.push(sep);
      }
      const k = document.createElement('kbd');
      k.textContent = lbl;
      nodes.push(k);
    });
    container.replaceChildren(...nodes);
  }

  function getHotkeyLabels(hk) {
    if (hk === 'win+alt') return ['Win', 'Alt'];
    if (hk === 'right_alt') return ['Right Alt'];
    return ['Ctrl', 'Alt'];
  }

  function getLockHotkeyLabels(hk, doubleTapOn) {
    if (!doubleTapOn) return ['Ctrl', 'Alt', 'Space'];
    if (hk === 'win+alt') return ['Win', '2× Alt'];
    if (hk === 'right_alt') return ['2× Right Alt'];
    return ['Ctrl', '2× Alt'];
  }

  function switchView(name) {
    document.querySelectorAll('.nav-item').forEach(el => el.classList.toggle('active', el.dataset.tab === name));
    document.querySelectorAll('.view').forEach(el => el.classList.toggle('active', el.id === 'view-' + name));
    if (name === 'settings') refreshSnapshot();
  }

  function applySnapshot(snap) {
    if (!snap) return;
    state = snap;
    const running = !!snap.running;
    const cfg = snap.cfg || {};
    const hw = snap.hw || {};
    const model = cfg.model || 'groq-whisper-large-v3-turbo';
    const isCloud = !!snap.is_cloud;
    const hasKey = !!snap.has_groq_key;
    const cloudActive = isCloud && hasKey;

    document.getElementById('lbl-version').textContent = 'v' + (snap.version || '2.2.0');
    document.getElementById('hw-subtitle').textContent = `${hw.os || 'Windows'} • ${hw.ram || ''} • ${cloudActive ? 'Groq Cloud Turbo' : 'Local Fallback'}`;

    const sDot = document.getElementById('sidebar-dot');
    const hDot = document.getElementById('hero-dot');
    const sBtn = document.getElementById('sidebar-toggle-btn');
    const hBtn = document.getElementById('hero-toggle-btn');
    const heroCard = document.getElementById('hero-card');
    const heroBadge = document.getElementById('hero-badge');

    sDot.className = 'status-dot' + (running ? ' online' : '');
    hDot.className = 'status-dot' + (running ? ' online' : '');
    heroCard.classList.toggle('online', running);
    heroBadge.classList.toggle('online', running);

    if (running) {
      document.getElementById('sidebar-status-txt').textContent = 'Engine Online';
      document.getElementById('sidebar-status-meta').textContent = cloudActive ? 'Groq Cloud • VAD Live' : (snap.pids && snap.pids.length ? `PID ${snap.pids[0]} • Local` : 'Local Server Active');
      sBtn.textContent = 'Stop Engine';
      sBtn.className = 'dock-btn stop';
      document.getElementById('hero-badge-txt').textContent = cloudActive ? 'CLOUD TURBO ACTIVE' : 'LOCAL ENGINE ACTIVE';
      document.getElementById('hero-title').textContent = cloudActive ? 'Groq Cloud Turbo Active' : 'Speech Engine Active (Local)';
      document.getElementById('hero-desc').textContent = cloudActive
        ? 'Streaming live VAD chunks to Groq Whisper Large-v3-Turbo for instant paste on release.'
        : (isCloud ? 'Running on tuned local fallback until you add a Groq API key in Settings.' : 'Listening globally with local whisper-server + live VAD chunking.');
      hBtn.textContent = 'Stop Engine';
      hBtn.className = 'btn-danger';
    } else {
      document.getElementById('sidebar-status-txt').textContent = 'Engine Stopped';
      document.getElementById('sidebar-status-meta').textContent = 'Ready to launch';
      sBtn.textContent = 'Start Engine';
      sBtn.className = 'dock-btn start';
      document.getElementById('hero-badge-txt').textContent = 'ENGINE STOPPED';
      document.getElementById('hero-title').textContent = 'Speech Engine Inactive';
      document.getElementById('hero-desc').textContent = 'Start the speech engine to enable ultra-fast streaming voice dictation across any Windows app.';
      hBtn.textContent = 'Start Engine';
      hBtn.className = 'btn-primary';
    }
    sBtn.disabled = false;
    hBtn.disabled = false;

    document.getElementById('stat-model').textContent = model;
    document.getElementById('stat-ram-foot').textContent = snap.model_ram || 'Cloud ~150 ms';
    document.getElementById('stat-threads').textContent = (cfg.streaming_vad_enabled !== false) ? 'Live VAD Stream' : 'Batch Release';
    const engModeEl = document.getElementById('stat-engine-mode');
    if (engModeEl) engModeEl.textContent = cloudActive ? 'Groq Cloud + Local Fallback' : (hw.threads || 'Local CPU');
    const ruleCount = Object.keys(cfg.word_replacements || {}).length;
    const vocabCount = (cfg.custom_vocabulary || []).length;
    document.getElementById('stat-lex').textContent = `${ruleCount} Rule${ruleCount === 1 ? '' : 's'}`;
    document.getElementById('stat-vocab').textContent = `${vocabCount} Vocab Terms`;
    document.getElementById('nav-lex-count').textContent = String(ruleCount);
    document.getElementById('stat-privacy').textContent = cloudActive ? 'Groq HTTPS' : (cfg.save_training_audio ? 'Opt-In Vault' : 'RAM Only');
    const privSubEl = document.getElementById('stat-privacy-sub');
    if (privSubEl) privSubEl.textContent = cloudActive ? 'DPAPI Key • In-Memory WAV' : '100% Local Loopback';

    const hk = cfg.hotkey || 'ctrl+alt';
    const dblOn = cfg.double_tap_lock !== false;
    renderKbdSequence(document.getElementById('hotkey-display'), getHotkeyLabels(hk));
    renderKbdSequence(document.getElementById('lock-hotkey-display'), getLockHotkeyLabels(hk, dblOn));
    renderKbdSequence(document.getElementById('shortcut-lock-display'), getLockHotkeyLabels(hk, true));

    const micSel = document.getElementById('set-mic');
    const micOpts = (snap.devices || []).map(d => {
      const opt = document.createElement('option');
      opt.value = d.id === null ? '__default__' : String(d.id);
      opt.text = d.name;
      if ((d.id === null && (cfg.mic_device === null || cfg.mic_device === undefined)) || d.id === cfg.mic_device) {
        opt.selected = true;
      }
      return opt;
    });
    micSel.replaceChildren(...micOpts);

    document.getElementById('set-model').value = model;
    updateModelButtons(snap);
    const chkStream = document.getElementById('chk-streaming-vad');
    if (chkStream) chkStream.checked = cfg.streaming_vad_enabled !== false;
    const keyStatus = document.getElementById('lbl-groq-status');
    const keyInput = document.getElementById('in-groq-key');
    if (keyStatus && keyInput) {
      if (snap.has_groq_key) {
        keyStatus.textContent = `Groq key active (${snap.groq_key_masked || 'configured'}) • DPAPI encrypted`;
        keyInput.placeholder = snap.groq_key_masked || 'gsk_... (saved)';
      } else {
        keyStatus.textContent = 'No Groq key saved yet • Using local fallback until key is added';
        keyInput.placeholder = 'gsk_... (or set GROQ_API_KEY)';
      }
    }
    const chkDbl = document.getElementById('chk-double-tap');
    if (chkDbl) chkDbl.checked = dblOn;
    document.getElementById('chk-hud').checked = !!cfg.hud_visible;
    document.getElementById('chk-autostart').checked = !!snap.autostart;
    const chkZero = document.getElementById('chk-zero-clipboard');
    if (chkZero) chkZero.checked = !!cfg.zero_clipboard_typing;
    document.getElementById('chk-save-audio').checked = !!cfg.save_training_audio;
    document.getElementById('lbl-vault-path').textContent = `${snap.vault_mb || '0.00'} MB in %LocalAppData%\\HushFlow (User-Only ACL)`;

    ['seg-hotkey', 'onboard-seg-hotkey'].forEach(id => {
      document.querySelectorAll(`#${id} .seg-btn`).forEach(b => b.classList.toggle('active', b.dataset.val === hk));
    });
    document.querySelectorAll('#seg-cleanup .seg-btn').forEach(b => b.classList.toggle('active', b.dataset.val === (cfg.cleanup_level || 'medium')));

    if (snap.show_onboarding) {
      document.getElementById('onboard-modal').classList.add('open');
    } else {
      document.getElementById('onboard-modal').classList.remove('open');
    }

    renderRules();
    renderFeed(snap.feed || []);
  }

  function updateModelButtons(snap) {
    const sBtn = document.getElementById('btn-dl-model');
    const sProg = document.getElementById('set-model-prog');
    const oBtn = document.getElementById('onboard-dl-btn');
    const oDesc = document.getElementById('onboard-model-desc');
    const oProg = document.getElementById('onboard-prog');
    const isCloud = !!(snap && snap.is_cloud);
    const hasKey = !!(snap && snap.has_groq_key);
    const isReady = !!(snap && snap.model_ready);
    const sizeMb = (snap && snap.model_size_mb) || 190;

    if (isCloud) {
      if (hasKey) {
        sBtn.textContent = 'Cloud Ready';
        sBtn.disabled = true;
        sProg.style.width = '100%';
        oBtn.textContent = 'Cloud Ready';
        oBtn.disabled = true;
        oDesc.textContent = 'Groq Cloud Whisper Turbo is armed with live VAD streaming!';
        oProg.style.width = '100%';
      } else if (snap.fallback_ready) {
        sBtn.textContent = 'Fallback Ready';
        sBtn.disabled = true;
        sProg.style.width = '100%';
        oBtn.textContent = 'Fallback Ready';
        oBtn.disabled = true;
        oDesc.textContent = 'Offline local model is ready! Paste an optional Groq API key below for ~150 ms cloud speed.';
        oProg.style.width = '100%';
      } else {
        sBtn.textContent = 'Download Local (190 MB)';
        sBtn.disabled = false;
        sProg.style.width = '0%';
        oBtn.textContent = 'Download Local (190 MB)';
        oBtn.disabled = false;
        oDesc.textContent = 'Paste a Groq API key below for ~150 ms cloud speed, or download the 190 MB offline model.';
        oProg.style.width = '0%';
      }
      return;
    }

    if (isReady) {
      sBtn.textContent = 'Installed';
      sBtn.disabled = true;
      sProg.style.width = '100%';
      oBtn.textContent = 'Ready';
      oBtn.disabled = true;
      oDesc.textContent = 'Local quantized speech model detected and SHA-256 verified.';
      oProg.style.width = '100%';
    } else {
      sBtn.textContent = `Download (${sizeMb} MB)`;
      sBtn.disabled = false;
      sProg.style.width = '0%';
      oBtn.textContent = `Download (${sizeMb} MB)`;
      oBtn.disabled = false;
      oDesc.textContent = `Download local GGML model (${sizeMb} MB) with SHA-256 verification.`;
      oProg.style.width = '0%';
    }
  }

  function renderRules() {
    const q = (document.getElementById('filter-rules').value || '').toLowerCase();
    const reps = (state.cfg && state.cfg.word_replacements) || {};
    const list = document.getElementById('rules-list');
    const entries = Object.entries(reps).filter(([k, v]) => k.toLowerCase().includes(q) || v.toLowerCase().includes(q));
    if (!entries.length) {
      const emptyEl = document.createElement('div');
      emptyEl.style.textAlign = 'center';
      emptyEl.style.color = 'var(--text-muted)';
      emptyEl.style.padding = '26px';
      emptyEl.style.fontSize = '12px';
      emptyEl.textContent = 'No replacement rules found. Add a misheard phrase above or press Alt + Z after dictating.';
      list.replaceChildren(emptyEl);
      return;
    }
    const rows = entries.map(([k, v]) => {
      const row = document.createElement('div');
      row.className = 'rule-row';
      const pair = document.createElement('div');
      pair.className = 'rule-pair';
      const sSpan = document.createElement('span'); sSpan.className = 'pill-word'; sSpan.textContent = k;
      const arr = document.createElement('span'); arr.style.color = 'var(--text-muted)'; arr.textContent = '→';
      const tSpan = document.createElement('span'); tSpan.className = 'pill-target'; tSpan.textContent = v;
      pair.append(sSpan, arr, tSpan);
      const del = document.createElement('button');
      del.className = 'btn-secondary';
      del.style.height = '26px'; del.style.padding = '0 10px'; del.style.fontSize = '11px';
      del.textContent = 'Remove';
      del.addEventListener('click', () => deleteRule(k));
      row.append(pair, del);
      return row;
    });
    list.replaceChildren(...rows);
  }

  function renderFeed(items) {
    const box = document.getElementById('feed-list');
    const rows = items.slice().reverse().map(it => {
      const el = document.createElement('div');
      el.className = 'feed-item';
      const ts = document.createElement('span'); ts.className = 'feed-ts'; ts.textContent = it.ts || '';
      const txt = document.createElement('span'); txt.className = 'feed-txt'; txt.textContent = it.cleaned || '';
      const cp = document.createElement('button');
      cp.className = 'btn-secondary';
      cp.style.height = '24px'; cp.style.padding = '0 9px'; cp.style.fontSize = '11px';
      cp.textContent = 'Copy';
      cp.addEventListener('click', () => navigator.clipboard.writeText(it.cleaned || ''));
      el.append(ts, txt, cp);
      return el;
    });
    box.replaceChildren(...rows);
  }

  window.onEngineStatePush = (snap) => applySnapshot(snap);
  window.onLiveTranscript = (item) => {
    if (!state.feed) state.feed = [];
    state.feed.push(item);
    if (state.feed.length > 15) state.feed.shift();
    renderFeed(state.feed);
  };

  window.onMicLevel = (level, active) => {
    const count = Math.floor(level * 24);
    for (let i = 0; i < 24; i++) {
      const seg = document.getElementById('vu-' + i);
      if (!seg) continue;
      seg.className = i < count ? (i >= 18 ? 'vu-seg hot' : 'vu-seg on') : 'vu-seg';
    }
    const btn = document.getElementById('btn-mic-test');
    const lbl = document.getElementById('mic-status-lbl');
    if (active) {
      btn.textContent = 'Stop Test';
      lbl.textContent = count > 0 ? `Signal active (${Math.round(level * 100)}%)` : 'Listening for speech...';
    } else {
      btn.textContent = 'Test Microphone';
      lbl.textContent = 'Mic idle (privacy indicator remains off until dictation or test)';
    }
  };

  window.onModelProgress = (pct, statusMsg) => {
    const w = Math.round(pct * 100) + '%';
    document.getElementById('set-model-prog').style.width = w;
    document.getElementById('onboard-prog').style.width = w;
    if (statusMsg) document.getElementById('onboard-model-desc').textContent = statusMsg;
  };

  async function refreshSnapshot() {
    if (window.pywebview && window.pywebview.api) {
      const snap = await window.pywebview.api.get_snapshot();
      applySnapshot(snap);
    }
  }

  async function toggleEngine() {
    document.getElementById('sidebar-toggle-btn').disabled = true;
    document.getElementById('hero-toggle-btn').disabled = true;
    document.getElementById('sidebar-dot').className = 'status-dot busy';
    document.getElementById('sidebar-status-txt').textContent = state.running ? 'Stopping...' : 'Starting...';
    const snap = await window.pywebview.api.toggle_engine();
    applySnapshot(snap);
  }

  async function toggleMicTest() { await window.pywebview.api.toggle_mic_test(); }
  async function addRule() {
    const sp = document.getElementById('in-spoken').value.trim();
    const co = document.getElementById('in-corrected').value.trim();
    if (!sp || !co) return;
    document.getElementById('in-spoken').value = '';
    document.getElementById('in-corrected').value = '';
    applySnapshot(await window.pywebview.api.add_rule(sp, co));
  }
  async function deleteRule(k) { applySnapshot(await window.pywebview.api.delete_rule(k)); }
  async function setHotkey(val) { applySnapshot(await window.pywebview.api.update_setting('hotkey', val)); }
  async function setCleanup(val) { applySnapshot(await window.pywebview.api.update_setting('cleanup_level', val)); }
  async function onToggleSetting(k, v) { applySnapshot(await window.pywebview.api.update_setting(k, v)); }
  async function onMicChanged() {
    const raw = document.getElementById('set-mic').value;
    const val = raw === '__default__' ? null : parseInt(raw, 10);
    applySnapshot(await window.pywebview.api.update_setting('mic_device', val));
  }
  function toggleGroqKeyVis() {
    const inp = document.getElementById('in-groq-key');
    const btn = document.getElementById('btn-toggle-key');
    if (!inp || !btn) return;
    inp.type = inp.type === 'password' ? 'text' : 'password';
    btn.textContent = inp.type === 'password' ? 'Show' : 'Hide';
  }
  async function saveGroqKey(inputId) {
    const inp = document.getElementById(inputId);
    const val = inp ? inp.value.trim() : '';
    const st = document.getElementById('lbl-groq-status');
    if (st) st.textContent = val ? 'Testing Groq connection...' : 'Clearing key...';
    const snap = await window.pywebview.api.save_groq_api_key(val, true);
    if (inp) inp.value = '';
    applySnapshot(snap);
    if (st && snap && snap.key_message) st.textContent = snap.key_message;
    const oDesc = document.getElementById('onboard-model-desc');
    if (oDesc && snap && snap.key_message) oDesc.textContent = snap.key_message;
  }
  async function onModelChanged() {
    const val = document.getElementById('set-model').value;
    applySnapshot(await window.pywebview.api.select_model(val));
  }
  async function downloadSelectedModel() {
    document.getElementById('btn-dl-model').textContent = 'Downloading...';
    document.getElementById('btn-dl-model').disabled = true;
    const chosen = document.getElementById('set-model').value;
    const target = state.is_cloud ? ((state.cfg && state.cfg.local_fallback_model) || 'small.en-q5_1') : chosen;
    applySnapshot(await window.pywebview.api.download_model(target));
  }
  async function onboardDownloadModel() {
    document.getElementById('onboard-dl-btn').textContent = 'Downloading...';
    document.getElementById('onboard-dl-btn').disabled = true;
    const target = state.is_cloud ? ((state.cfg && state.cfg.local_fallback_model) || 'small.en-q5_1') : (state.cfg.model || 'small.en-q5_1');
    applySnapshot(await window.pywebview.api.download_model(target));
  }
  async function onToggleAutoStart(enabled) { applySnapshot(await window.pywebview.api.set_autostart(enabled)); }
  async function purgeVault() { applySnapshot(await window.pywebview.api.purge_vault()); }
  async function openDataFolder() { await window.pywebview.api.open_data_folder(); }
  async function openQuickFix() { await window.pywebview.api.open_quickfix(); }
  async function openOnboarding() { document.getElementById('onboard-modal').classList.add('open'); }
  async function finishOnboarding() {
    document.getElementById('onboard-modal').classList.remove('open');
    applySnapshot(await window.pywebview.api.complete_onboarding());
  }
  function copyPractice() {
    const v = document.getElementById('practice-box').value;
    if (v) navigator.clipboard.writeText(v);
  }
  async function clearFeed() {
    document.getElementById('practice-box').value = '';
    applySnapshot(await window.pywebview.api.clear_feed());
  }
  async function hideToTray() { await window.pywebview.api.hide_to_tray(); }
  async function quitAll() { await window.pywebview.api.quit_all(); }

  function bindUiEvents() {
    document.querySelectorAll('.nav-item[data-tab]').forEach(el => {
      el.addEventListener('click', () => switchView(el.dataset.tab));
    });
    const clickMap = {
      'sidebar-toggle-btn': toggleEngine,
      'hero-toggle-btn': toggleEngine,
      'btn-hide-tray': hideToTray,
      'btn-quit-all': quitAll,
      'btn-quickfix-overview': openQuickFix,
      'btn-quickfix-lexicon': openQuickFix,
      'btn-mic-test': toggleMicTest,
      'btn-copy-practice': copyPractice,
      'btn-clear-feed': clearFeed,
      'btn-add-rule': addRule,
      'btn-open-onboarding': openOnboarding,
      'btn-dl-model': downloadSelectedModel,
      'onboard-dl-btn': onboardDownloadModel,
      'btn-toggle-key': toggleGroqKeyVis,
      'btn-save-key': () => saveGroqKey('in-groq-key'),
      'btn-onboard-save-key': () => saveGroqKey('onboard-groq-key'),
      'btn-open-folder': openDataFolder,
      'btn-purge-vault': purgeVault,
      'btn-finish-onboarding': finishOnboarding,
    };
    Object.entries(clickMap).forEach(([id, fn]) => {
      const el = document.getElementById(id);
      if (el) el.addEventListener('click', fn);
    });

    const toggleMap = {
      'chk-streaming-vad': 'streaming_vad_enabled',
      'chk-double-tap': 'double_tap_lock',
      'chk-hud': 'hud_visible',
      'chk-zero-clipboard': 'zero_clipboard_typing',
      'chk-save-audio': 'save_training_audio',
    };
    Object.entries(toggleMap).forEach(([id, key]) => {
      const el = document.getElementById(id);
      if (el) el.addEventListener('change', (e) => onToggleSetting(key, e.target.checked));
    });

    document.getElementById('chk-autostart').addEventListener('change', (e) => onToggleAutoStart(e.target.checked));
    document.getElementById('filter-rules').addEventListener('input', renderRules);
    document.getElementById('set-mic').addEventListener('change', onMicChanged);
    document.getElementById('set-model').addEventListener('change', onModelChanged);

    ['seg-hotkey', 'onboard-seg-hotkey'].forEach(containerId => {
      document.querySelectorAll(`#${containerId} .seg-btn[data-val]`).forEach(btn => {
        btn.addEventListener('click', () => setHotkey(btn.dataset.val));
      });
    });
    document.querySelectorAll('#seg-cleanup .seg-btn[data-val]').forEach(btn => {
      btn.addEventListener('click', () => setCleanup(btn.dataset.val));
    });
  }

  bindUiEvents();
  window.addEventListener('pywebviewready', refreshSnapshot);
