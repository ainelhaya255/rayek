(() => {
  const state = {
    pin: localStorage.getItem('rayek_pin') || '',
    conversationId: localStorage.getItem('rayek_conv_id') || null,
    settings: null,
    presets: {},
    currentPath: '.',
    busy: false,
    recognition: null,
    recording: false,
    attachments: [],
    autoSpeak: localStorage.getItem('rayek_auto_speak') === '1',
  };

  const $ = (id) => document.getElementById(id);

  function toast(msg, ms = 2600) {
    const el = $('toast');
    el.textContent = msg;
    el.classList.remove('hidden');
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.add('hidden'), ms);
  }

  function escapeHtml(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function renderMarkdown(text) {
    const parts = String(text ?? '').split(/(```[\s\S]*?```)/g);
    return parts
      .map((part) => {
        if (part.startsWith('```') && part.endsWith('```')) {
          const inner = part.slice(3, -3);
          const nl = inner.indexOf('\n');
          const lang = nl >= 0 ? inner.slice(0, nl).trim() : 'code';
          const code = nl >= 0 ? inner.slice(nl + 1) : inner;
          const escaped = escapeHtml(code.trimEnd());
          return `<div class="code-block"><div class="code-head"><span>${escapeHtml(lang || 'code')}</span><button type="button" class="copy-code-btn" data-copy="${encodeURIComponent(code.trimEnd())}">نسخ</button></div><pre><code>${escaped}</code></pre></div>`;
        }
        let html = escapeHtml(part);
        html = html.replace(/!\[([^\]]*)\]\(((?:https?:\/\/|\/api\/images\/)[^\s)]+)\)/g, '<img class="chat-img" src="$2" alt="$1" loading="lazy" />');
        html = html.replace(/\[([^\]]+)\]\((\/api\/files\/download[^\s)]+)\)/g, '<button type="button" class="download-btn" data-download="$2">$1</button>');
        html = html.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
        html = html.replace(/`([^`\n]+)`/g, '<code>$1</code>');
        html = html.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
        const paras = html.split(/\n{2,}/).filter((p) => p.trim());
        if (!paras.length) return '';
        return paras.map((p) => `<p>${p.replace(/\n/g, '<br>')}</p>`).join('');
      })
      .join('');
  }

  // --- Voice replies (browser speechSynthesis, no server TTS) ---
  function speakableText(text) {
    return String(text ?? '')
      .replace(/```[\s\S]*?```/g, ' ')
      .replace(/!\[[^\]]*\]\([^)]+\)/g, ' ')
      .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
      .replace(/https?:\/\/\S+/g, ' ')
      .replace(/[*_`#>]/g, '')
      .replace(/\s+/g, ' ')
      .trim()
      .slice(0, 1200);
  }

  function speakText(text) {
    if (!('speechSynthesis' in window)) { toast('المتصفح ده ما بيدعمش النطق الصوتي'); return; }
    const clean = speakableText(text);
    if (!clean) return;
    if (window.speechSynthesis.speaking) { window.speechSynthesis.cancel(); return; }
    const utter = new SpeechSynthesisUtterance(clean);
    utter.lang = 'ar-EG';
    const voices = window.speechSynthesis.getVoices();
    const arabic = voices.find((v) => /^ar[-_]EG/i.test(v.lang)) || voices.find((v) => /^ar/i.test(v.lang));
    if (arabic) utter.voice = arabic;
    utter.rate = 1;
    window.speechSynthesis.speak(utter);
  }

  function updateAutoSpeakBtn() {
    const btn = $('btn-auto-speak');
    if (!btn) return;
    btn.textContent = state.autoSpeak ? '🔊' : '🔇';
    btn.title = state.autoSpeak ? 'النطق التلقائي شغال — دوس عشان تقفله' : 'النطق التلقائي مقفول — دوس عشان تشغّله';
    btn.setAttribute('aria-pressed', String(state.autoSpeak));
  }

  // --- PIN-protected document download (fetch as blob with PIN header) ---
  async function downloadFile(url) {
    try {
      toast('جارٍ تجهيز الملف...', 6000);
      const headers = {};
      if (state.pin) headers['X-Agent-Pin'] = state.pin;
      const res = await fetch(url, { headers });
      if (res.status === 401) { $('pin-modal').classList.remove('hidden'); throw new Error('رمز الدخول مطلوب'); }
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const blob = await res.blob();
      const cd = res.headers.get('Content-Disposition') || '';
      const match = cd.match(/filename\*=UTF-8''([^;]+)|filename="?([^";]+)"?/i);
      const name = match ? decodeURIComponent(match[1] || match[2]) : 'rayek-document';
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 4000);
      toast('اتنزّل ✅');
    } catch (err) {
      toast(`ما اتنزّلش: ${err.message}`, 5000);
    }
  }


  async function api(path, options = {}) {
    const headers = { 'Content-Type': 'application/json', ...(options.headers || {}) };
    if (state.pin) headers['X-Agent-Pin'] = state.pin;
    const res = await fetch(path, { ...options, headers });
    if (res.status === 401) {
      $('pin-modal').classList.remove('hidden');
      throw new Error('رمز الدخول مطلوب');
    }
    let data = null;
    try { data = await res.json(); } catch { data = null; }
    if (!res.ok) throw new Error((data && (data.detail || data.error)) || `HTTP ${res.status}`);
    if (!data || typeof data !== 'object') {
      throw new Error('الرد مش واصل من رايق (اللينك ممكن يكون اتجدد). حدّث الصفحة وحاول تاني، أو اطلب اللينك الجديد.');
    }
    return data;
  }

  // --- Navigation ---
  function switchTab(tab) {
    document.querySelectorAll('.nav-btn').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
    document.querySelectorAll('.view').forEach((v) => v.classList.toggle('active', v.id === `view-${tab}`));
    if (tab === 'files') loadFiles(state.currentPath);
    if (tab === 'tasks') {
      loadTasks();
      loadMemories();
    }
    if (tab === 'auto') loadAutomations();
    if (tab === 'settings') loadSettings();
  }

  // --- Header & Settings ---
  function updateHeaderFromSettings() {
    if (!state.settings) return;
    const s = state.settings;
    const preset = (s.presets || {})[s.provider] || {};
    const isCloud = preset.kind === 'cloud';
    $('header-agent-name').textContent = s.agent_name || 'رايق';
    $('header-model-label').textContent = `${s.provider} · ${s.model || 'بدون موديل'}`;
    $('provider-dot').classList.toggle('cloud', isCloud);
    const badge = $('active-provider-badge');
    badge.textContent = isCloud ? 'API سحابي' : 'محلي مفتوح';
    badge.classList.toggle('cloud', isCloud);
  }

  async function loadSettings() {
    const data = await api('/api/settings');
    state.settings = data;
    state.presets = data.presets || {};
    updateHeaderFromSettings();

    const sel = $('set-provider');
    sel.innerHTML = Object.entries(state.presets)
      .map(([key, p]) => `<option value="${key}">${escapeHtml(p.label)}</option>`)
      .join('');
    sel.value = data.provider;
    $('set-provider-notes').textContent = (state.presets[data.provider] || {}).notes || '';
    $('set-base-url').value = data.base_url || '';
    $('set-model').value = data.model || '';
    $('set-api-key').value = '';
    $('set-key-status').textContent = data.api_key_set ? `(محفوظ: ${data.api_key_masked})` : '(غير مضبوط)';
    $('set-agent-name').value = data.agent_name || 'رايق';
    $('set-max-steps').value = data.max_steps || 6;
    $('set-temp').value = data.temperature ?? 0.4;
    $('set-system-prompt').value = data.system_prompt || '';
    $('set-allow-shell').checked = Boolean(data.allow_shell);
    $('set-allow-web').checked = Boolean(data.allow_web);
    $('set-pin').value = '';
    $('set-pin-status').textContent = data.agent_pin_set ? '(مفعّل)' : '(معطّل)';
    $('set-tg-token').value = '';
    $('set-tg-status').textContent = data.telegram_token_set ? `(محفوظ: ${data.telegram_token_masked})` : '(غير مضبوط)';
    $('set-tg-allowed').value = data.telegram_allowed_ids || '';
    $('set-tg-chat-id').value = data.telegram_default_chat_id || '';
    $('set-fb-page-id').value = data.facebook_page_id || '';
    $('set-fb-token').value = '';
    $('set-fb-status').textContent = data.facebook_token_set ? `(محفوظ: ${data.facebook_token_masked})` : '(غير مضبوط)';
    updateTelegramCard(data.telegram_runtime || {});
    renderRecommended(data.provider);
    renderQuickPresets();
  }


  function renderRecommended(providerKey) {
    const box = $('recommended-models');
    if (!box) return;
    const recs = (state.presets[providerKey] || {}).recommended_models || [];
    if (!recs.length) { box.innerHTML = ''; return; }
    box.innerHTML = '<p class="muted small-text">الموديلات المناسبة ليك — دوس على واحد عشان تختاره:</p>' +
      recs.map((r) => `
        <button type="button" class="rec-model" data-model="${escapeHtml(r.model)}">
          <strong dir="ltr">${escapeHtml(r.model)}</strong>
          <span>${escapeHtml(r.best_for)}</span>
        </button>`).join('');
    box.querySelectorAll('[data-model]').forEach((btn) => {
      btn.addEventListener('click', () => {
        $('set-model').value = btn.dataset.model;
        toast(`تم اختيار ${btn.dataset.model} — دوس حفظ الإعدادات`);
      });
    });
  }

  function renderQuickPresets() {
    const box = $('quick-presets-list');
    const cur = state.settings?.provider;
    box.innerHTML = Object.entries(state.presets)
      .map(
        ([key, p]) => `
        <button type="button" class="preset-item ${key === cur ? 'active' : ''}" data-preset="${key}">
          <div>
            <strong>${escapeHtml(p.label)}</strong>
            <span>${escapeHtml(p.default_model || 'مخصص')}</span>
          </div>
          <span class="pill ${p.kind === 'local' ? 'ok' : 'warn'}">${p.kind === 'local' ? 'محلي' : 'API'}</span>
        </button>` +
        ((p.recommended_models || []).map((r) => `
        <button type="button" class="preset-item rec-item ${key === cur && state.settings?.model === r.model ? 'active' : ''}" data-preset="${key}" data-model="${escapeHtml(r.model)}">
          <div>
            <strong dir="ltr">${escapeHtml(r.model)}</strong>
            <span>${escapeHtml(r.best_for)}</span>
          </div>
        </button>`).join(''))
      )
      .join('');
    box.querySelectorAll('[data-preset]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const key = btn.dataset.preset;
        const p = state.presets[key];
        try {
          const updated = await api('/api/settings', {
            method: 'PUT',
            body: JSON.stringify({ provider: key, base_url: p.base_url, model: btn.dataset.model || p.default_model }),
          });
          state.settings = updated;
          updateHeaderFromSettings();
          renderQuickPresets();
          $('model-sheet').classList.add('hidden');
          toast(`تم التبديل إلى ${p.label}`);
        } catch (err) {
          toast(err.message);
        }
      });
    });
  }

  // --- Chat ---
  function renderWelcome() {
    const box = $('chat-messages');
    box.innerHTML = `
      <div class="welcome-screen">
        <div class="welcome-head">
          <img src="/static/icon.svg" alt="رايق" />
          <h2>أهلاً، أنا Rayek وكيلك الخاص</h2>
          <p>مساعد شخصي، وكيل برمجة، وأتمتة — شغّال بموديل محلي مفتوح أو عبر API على هاتفك.</p>
        </div>
        <div class="starter-grid">
          <button type="button" class="starter-btn" data-prompt="ابحث على الويب عن أحدث أخبار الذكاء الاصطناعي مفتوح المصدر ولخّصها في 5 نقاط.">
            <strong>بحث وتلخيص</strong>
            <span>أخبار ومعلومات لحظية</span>
          </button>
          <button type="button" class="starter-btn" data-prompt="أنشئ ملف hello_api.py داخل مساحة العمل فيه مثال بسيط باستخدام FastAPI وجربه.">
            <strong>وكيل برمجة</strong>
            <span>إنشاء وتشغيل كود</span>
          </button>
          <button type="button" class="starter-btn" data-prompt="أضف مهمة: مراجعة خطة المشروع غداً الساعة 10 صباحاً، واحفظ في الذاكرة أنني أفضل اللغة العربية.">
            <strong>مهام وذاكرة</strong>
            <span>تذكير وتعلّم دائم</span>
          </button>
          <button type="button" class="starter-btn" data-prompt="اعرض لي قائمة الملفات في مساحة العمل والويبهوكس المتاحة للأتمتة.">
            <strong>فحص الأدوات</strong>
            <span>الملفات والأتمتة</span>
          </button>
        </div>
      </div>`;
    box.querySelectorAll('.starter-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        $('chat-input').value = btn.dataset.prompt;
        sendChat();
      });
    });
  }

  function appendMessage(msg, opts = {}) {
    if (!msg || typeof msg !== 'object') msg = { role: 'assistant', content: 'وصل رد غير متوقع من رايق. حدّث الصفحة وحاول تاني.' };
    msg = { role: msg.role || 'assistant', content: msg.content ?? '', ...msg };
    const box = $('chat-messages');
    const welcome = box.querySelector('.welcome-screen');
    if (welcome) welcome.remove();

    const wrap = document.createElement('div');
    wrap.className = `msg ${msg.role}`;

    let toolsHtml = '';
    if (Array.isArray(msg.tool_events) && msg.tool_events.length) {
      const items = msg.tool_events
        .map(
          (ev) => `<div class="tool-entry"><strong>${escapeHtml(ev.tool)}</strong>(${escapeHtml(JSON.stringify(ev.args || {}))})<pre>${escapeHtml(ev.result || '')}</pre></div>`
        )
        .join('');
      toolsHtml = `<details class="tools-used"><summary>استخدم ${msg.tool_events.length} أداة — اضغط لعرض التفاصيل</summary>${items}</details>`;
    }

    // Download chips straight from tool results (even if the model
    // forgot to paste the markdown download line).
    let downloadsHtml = '';
    if (Array.isArray(msg.tool_events)) {
      const seen = new Set();
      const chips = [];
      for (const ev of msg.tool_events) {
        const m = String(ev.result || '').match(/\/api\/files\/download\?path=[^"\\\s]+/);
        if (m && !seen.has(m[0])) {
          seen.add(m[0]);
          if (!String(msg.content || '').includes(m[0])) {
            chips.push(`<button type="button" class="download-btn" data-download="${escapeHtml(m[0])}">⬇️ تنزيل المستند</button>`);
          }
        }
      }
      if (chips.length) downloadsHtml = `<div class="download-row">${chips.join('')}</div>`;
    }

    const speakBtn = msg.role === 'assistant'
      ? '<button type="button" class="speak-btn" title="اسمع الرد صوت" aria-label="اسمع الرد صوت">🔊</button>'
      : '';
    const meta =
      msg.role === 'assistant'
        ? `<div class="msg-meta">${speakBtn}${msg.model ? `<span>${escapeHtml(msg.provider || '')}</span><span>${escapeHtml(msg.model)}</span>` : ''}</div>`
        : '';

    wrap.innerHTML = `${toolsHtml}<div class="msg-bubble">${renderMarkdown(msg.content)}</div>${downloadsHtml}${meta}`;
    wrap.querySelectorAll('.copy-code-btn').forEach((b) => {
      b.addEventListener('click', () => {
        navigator.clipboard?.writeText(decodeURIComponent(b.dataset.copy)).then(() => toast('تم نسخ الكود'));
      });
    });
    wrap.querySelectorAll('[data-download]').forEach((b) => {
      b.addEventListener('click', () => downloadFile(b.dataset.download));
    });
    const speak = wrap.querySelector('.speak-btn');
    if (speak) speak.addEventListener('click', () => speakText(msg.content));
    box.appendChild(wrap);
    box.scrollTop = box.scrollHeight;
    if (opts.speak && state.autoSpeak && msg.role === 'assistant') speakText(msg.content);
  }

  async function loadConversation(cid) {
    if (!cid) {
      renderWelcome();
      return;
    }
    state.conversationId = cid;
    localStorage.setItem('rayek_conv_id', cid);
    try {
      const data = await api(`/api/conversations/${cid}/messages`);
      const box = $('chat-messages');
      box.innerHTML = '';
      if (!Array.isArray(data.messages) || !data.messages.length) return renderWelcome();
      data.messages.forEach(appendMessage);
    } catch {
      renderWelcome();
    }
  }

  async function startNewChat() {
    state.conversationId = null;
    localStorage.removeItem('rayek_conv_id');
    renderWelcome();
    switchTab('chat');
    $('conv-drawer').classList.add('hidden');
  }

  function renderAttachChips() {
    const box = $('attach-chips');
    if (!state.attachments.length) { box.classList.add('hidden'); box.innerHTML = ''; return; }
    box.classList.remove('hidden');
    box.innerHTML = state.attachments.map((a, i) => `<span class="attach-chip">📎 ${escapeHtml(a.name)} <button type="button" data-rm="${i}" aria-label="شيل الملف">✕</button></span>`).join('');
    box.querySelectorAll('[data-rm]').forEach((b) => b.addEventListener('click', () => { state.attachments.splice(Number(b.dataset.rm), 1); renderAttachChips(); }));
  }

  async function handleFiles(files) {
    for (const file of [...files].slice(0, 5)) {
      if (file.size > 15 * 1024 * 1024) { toast(`«${file.name}» أكبر من 15 ميجا`); continue; }
      toast(`جارٍ رفع «${file.name}»...`, 8000);
      try {
        const b64 = await new Promise((resolve, reject) => {
          const r = new FileReader();
          r.onload = () => resolve(String(r.result).split(',')[1] || '');
          r.onerror = reject;
          r.readAsDataURL(file);
        });
        const res = await api('/api/upload', { method: 'POST', body: JSON.stringify({ filename: file.name, content_base64: b64 }) });
        state.attachments.push(res);
        renderAttachChips();
        toast(`اترفع «${file.name}» ✅ اكتب سؤالك ودوس إرسال`);
      } catch (err) { toast(`ما اترفعش «${file.name}»: ${err.message}`, 5000); }
    }
  }

  async function sendChat() {
    if (state.busy) return;
    const input = $('chat-input');
    const text = input.value.trim();
    if (!text && !state.attachments.length) return;
    const attachments = state.attachments.map((a) => a.path);
    const attachLabel = state.attachments.length ? ` 📎 ${state.attachments.map((a) => a.name).join('، ')}` : '';
    state.attachments = [];
    renderAttachChips();

    input.value = '';
    input.style.height = 'auto';
    state.busy = true;
    $('btn-send').disabled = true;

    appendMessage({ role: 'user', content: (text || 'لخّص الملف المرفق') + attachLabel });

    const typing = document.createElement('div');
    typing.className = 'msg assistant';
    typing.innerHTML = '<div class="msg-bubble typing-indicator">جارٍ التفكير وتنفيذ الأدوات...</div>';
    $('chat-messages').appendChild(typing);
    $('chat-messages').scrollTop = $('chat-messages').scrollHeight;

    try {
      const res = await api('/api/chat', {
        method: 'POST',
        body: JSON.stringify({
          conversation_id: state.conversationId,
          message: text,
          attachments,
          use_tools: $('chk-use-tools').checked,
        }),
      });
      typing.remove();
      if (!res || !res.message || typeof res.message !== 'object') {
        throw new Error('الرد مش واصل من رايق (اللينك ممكن يكون اتجدد). حدّث الصفحة وحاول تاني، أو اطلب اللينك الجديد.');
      }
      state.conversationId = res.conversation_id;
      localStorage.setItem('rayek_conv_id', res.conversation_id);
      appendMessage(res.message, { speak: true });
    } catch (err) {
      typing.remove();
      appendMessage({ role: 'assistant', content: `حدث خطأ: ${err.message}` });
    } finally {
      state.busy = false;
      $('btn-send').disabled = false;
    }
  }

  async function openConversationsDrawer() {
    $('conv-drawer').classList.remove('hidden');
    const box = $('conversations-list');
    try {
      const data = await api('/api/conversations');
      if (!data.conversations.length) {
        box.innerHTML = '<div class="empty-state">لا توجد محادثات محفوظة بعد.</div>';
        return;
      }
      box.innerHTML = data.conversations
        .map(
          (c) => `
          <div class="list-row">
            <div class="row-main" data-open-conv="${escapeHtml(c.id)}">
              <div class="row-title">${escapeHtml(c.title)}</div>
              <div class="row-sub">${escapeHtml(c.source === 'telegram' ? 'تليجرام' : 'ويب')} · ${c.message_count || 0} رسالة</div>
            </div>
            <button type="button" class="btn-sm btn-danger" data-del-conv="${escapeHtml(c.id)}">حذف</button>
          </div>`
        )
        .join('');
      box.querySelectorAll('[data-open-conv]').forEach((el) => {
        el.addEventListener('click', () => {
          loadConversation(el.dataset.openConv);
          switchTab('chat');
          $('conv-drawer').classList.add('hidden');
        });
      });
      box.querySelectorAll('[data-del-conv]').forEach((el) => {
        el.addEventListener('click', async () => {
          await api(`/api/conversations/${el.dataset.delConv}`, { method: 'DELETE' });
          if (state.conversationId === el.dataset.delConv) startNewChat();
          openConversationsDrawer();
        });
      });
    } catch (err) {
      box.innerHTML = `<div class="empty-state">${escapeHtml(err.message)}</div>`;
    }
  }

  // --- Voice Input (Arabic Web Speech API) ---
  function toggleVoice() {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      toast('المتصفح لا يدعم الإملاء الصوتي');
      return;
    }
    if (state.recording && state.recognition) {
      state.recognition.stop();
      return;
    }
    const rec = new SR();
    rec.lang = 'ar-EG';
    rec.interimResults = false;
    rec.onstart = () => {
      state.recording = true;
      $('btn-voice').classList.add('recording');
    };
    rec.onresult = (e) => {
      const txt = e.results?.[0]?.[0]?.transcript || '';
      if (txt) {
        const input = $('chat-input');
        input.value = (input.value ? input.value + ' ' : '') + txt;
      }
    };
    rec.onerror = () => toast('تعذّر التقاط الصوت');
    rec.onend = () => {
      state.recording = false;
      $('btn-voice').classList.remove('recording');
    };
    state.recognition = rec;
    rec.start();
  }

  // --- Files & Shell ---
  async function loadFiles(path = '.') {
    state.currentPath = path;
    $('files-current-path').innerHTML = `<bdi dir="ltr">${escapeHtml(path === '.' ? 'workspace/' : `workspace/${path}/`)}</bdi>`;
    const list = $('files-list');
    try {
      const data = await api(`/api/files?path=${encodeURIComponent(path)}`);
      let html = '';
      if (path !== '.' && path !== '') {
        const parent = path.includes('/') ? path.split('/').slice(0, -1).join('/') : '.';
        html += `<div class="list-row"><div class="row-main" data-dir="${escapeHtml(parent)}"><div class="row-title">↩ رجوع للمجلد الأعلى</div></div></div>`;
      }
      if (!data.files.length) {
        html += '<div class="empty-state">المجلد فارغ. أنشئ ملفاً أو اطلب من الوكيل كتابة كود!</div>';
      } else {
        html += data.files
          .map(
            (f) => `
            <div class="list-row">
              <div class="row-main" ${f.type === 'dir' ? `data-dir="${escapeHtml(f.path)}"` : `data-file="${escapeHtml(f.path)}"`}>
                <div class="row-title">${f.type === 'dir' ? '📁' : '📄'} <bdi dir="ltr">${escapeHtml(f.name)}</bdi></div>
                <div class="row-sub">${f.type === 'dir' ? 'مجلد' : `${f.size} بايت`}</div>
              </div>
            </div>`
          )
          .join('');
      }
      list.innerHTML = html;
      list.querySelectorAll('[data-dir]').forEach((el) => el.addEventListener('click', () => loadFiles(el.dataset.dir)));
      list.querySelectorAll('[data-file]').forEach((el) => el.addEventListener('click', () => openFileEditor(el.dataset.file)));
    } catch (err) {
      list.innerHTML = `<div class="empty-state">${escapeHtml(err.message)}</div>`;
    }
  }

  async function openFileEditor(path) {
    try {
      const data = await api(`/api/files/read?path=${encodeURIComponent(path)}`);
      $('editor-path').value = data.path;
      $('editor-content').value = data.content;
      $('file-editor-card').classList.remove('hidden');
    } catch (err) {
      toast(err.message);
    }
  }

  // --- Tasks & Memory ---
  async function loadTasks() {
    const box = $('tasks-list');
    try {
      const data = await api('/api/tasks');
      if (!data.tasks.length) {
        box.innerHTML = '<div class="empty-state">لا توجد مهام حالياً.</div>';
        return;
      }
      box.innerHTML = data.tasks
        .map(
          (t) => `
          <div class="list-row ${t.status === 'done' ? 'done' : ''}">
            <button type="button" class="task-check ${t.status === 'done' ? 'checked' : ''}" data-toggle-task="${t.id}" data-status="${t.status}">${t.status === 'done' ? '✓' : ''}</button>
            <div class="row-main">
              <div class="row-title">${escapeHtml(t.title)}</div>
              <div class="row-sub">${t.due_at ? `موعد: ${escapeHtml(t.due_at.replace('T', ' '))}` : 'بدون موعد'}</div>
            </div>
            <button type="button" class="btn-sm btn-danger" data-del-task="${t.id}">حذف</button>
          </div>`
        )
        .join('');
      box.querySelectorAll('[data-toggle-task]').forEach((b) => {
        b.addEventListener('click', async () => {
          const next = b.dataset.status === 'done' ? 'open' : 'done';
          await api(`/api/tasks/${b.dataset.toggleTask}`, { method: 'PATCH', body: JSON.stringify({ status: next }) });
          loadTasks();
        });
      });
      box.querySelectorAll('[data-del-task]').forEach((b) => {
        b.addEventListener('click', async () => {
          await api(`/api/tasks/${b.dataset.delTask}`, { method: 'DELETE' });
          loadTasks();
        });
      });
    } catch (err) {
      box.innerHTML = `<div class="empty-state">${escapeHtml(err.message)}</div>`;
    }
  }

  async function loadMemories() {
    const box = $('memories-list');
    try {
      const data = await api('/api/memories');
      if (!data.memories.length) {
        box.innerHTML = '<div class="empty-state">الذاكرة الدائمة فارغة.</div>';
        return;
      }
      box.innerHTML = data.memories
        .map(
          (m) => `
          <div class="list-row">
            <div class="row-main">
              <div class="row-title">${escapeHtml(m.content)}</div>
              <div class="row-sub">${escapeHtml(m.category)}</div>
            </div>
            <button type="button" class="btn-sm btn-danger" data-del-mem="${m.id}">حذف</button>
          </div>`
        )
        .join('');
      box.querySelectorAll('[data-del-mem]').forEach((b) => {
        b.addEventListener('click', async () => {
          await api(`/api/memories/${b.dataset.delMem}`, { method: 'DELETE' });
          loadMemories();
        });
      });
    } catch (err) {
      box.innerHTML = `<div class="empty-state">${escapeHtml(err.message)}</div>`;
    }
  }

  // --- Automation ---
  function updateTelegramCard(tg) {
    const pill = $('tg-status-pill');
    const desc = $('tg-status-desc');
    if (tg.status === 'running') {
      pill.textContent = tg.bot_username ? `متصل @${tg.bot_username}` : 'شغّال';
      pill.className = 'pill ok';
      desc.textContent = 'البوت يستقبل رسائلك على تليجرام الآن بدون الحاجة لـ IP عام.';
    } else if (tg.status === 'error') {
      pill.textContent = 'خطأ';
      pill.className = 'pill err';
      desc.textContent = tg.last_error || 'تحقق من صحة التوكن والإنترنت.';
    } else if (tg.configured) {
      pill.textContent = 'جارٍ التشغيل';
      pill.className = 'pill warn';
      desc.textContent = 'تم حفظ التوكن. اضغط إعادة تشغيل البوت لو احتجت.';
    } else {
      pill.textContent = 'غير مُعدّ';
      pill.className = 'pill';
      desc.textContent = 'أضف Bot Token من @BotFather داخل الإعدادات لتشغيل وكيلك داخل تليجرام.';
    }
  }

  async function loadAutomations() {
    const [settingsData, whData, notifData] = await Promise.all([
      api('/api/settings'),
      api('/api/webhooks'),
      api('/api/notifications'),
    ]);
    updateTelegramCard(settingsData.telegram_runtime || {});

    const whBox = $('webhooks-list');
    if (!whData.webhooks.length) {
      whBox.innerHTML = '<div class="empty-state">لا توجد Webhooks محفوظة بعد.</div>';
    } else {
      whBox.innerHTML = whData.webhooks
        .map(
          (w) => `
          <div class="list-row">
            <div class="row-main">
              <div class="row-title">${escapeHtml(w.name)} <span class="pill">${escapeHtml(w.method)}</span></div>
              <div class="row-sub" dir="ltr">${escapeHtml(w.url)}</div>
            </div>
            <div class="row-actions">
              <button type="button" class="btn-sm btn-ghost" data-test-wh="${w.id}">تجربة</button>
              <button type="button" class="btn-sm btn-danger" data-del-wh="${w.id}">حذف</button>
            </div>
          </div>`
        )
        .join('');
      whBox.querySelectorAll('[data-test-wh]').forEach((b) => {
        b.addEventListener('click', async () => {
          const r = await api(`/api/webhooks/${b.dataset.testWh}/test`, { method: 'POST', body: JSON.stringify({ payload: { source: 'rayek_test' } }) });
          toast(r.ok ? `نجح التشغيل (HTTP ${r.response.status})` : `فشل: ${r.error}`);
          loadAutomations();
        });
      });
      whBox.querySelectorAll('[data-del-wh]').forEach((b) => {
        b.addEventListener('click', async () => {
          await api(`/api/webhooks/${b.dataset.delWh}`, { method: 'DELETE' });
          loadAutomations();
        });
      });
    }

    const nBox = $('notifications-list');
    if (!notifData.notifications.length) {
      nBox.innerHTML = '<div class="empty-state">لا توجد تنبيهات بعد.</div>';
    } else {
      nBox.innerHTML = notifData.notifications
        .map(
          (n) => `<div class="list-row"><div class="row-main"><div class="row-title">${escapeHtml(n.title)}</div><div class="row-sub">${escapeHtml(n.body)}</div></div></div>`
        )
        .join('');
    }
  }

  // --- Wire Events ---
  function bindEvents() {
    document.querySelectorAll('.nav-btn').forEach((btn) => btn.addEventListener('click', () => switchTab(btn.dataset.tab)));

    $('btn-conversations').addEventListener('click', openConversationsDrawer);
    $('btn-close-drawer').addEventListener('click', () => $('conv-drawer').classList.add('hidden'));
    $('btn-drawer-new').addEventListener('click', startNewChat);
    $('btn-new-chat').addEventListener('click', startNewChat);
    updateAutoSpeakBtn();
    $('btn-auto-speak')?.addEventListener('click', () => {
      state.autoSpeak = !state.autoSpeak;
      localStorage.setItem('rayek_auto_speak', state.autoSpeak ? '1' : '0');
      updateAutoSpeakBtn();
      if (!state.autoSpeak && 'speechSynthesis' in window) window.speechSynthesis.cancel();
      toast(state.autoSpeak ? '🔊 النطق التلقائي اشتغل' : '🔇 النطق التلقائي اتقفل');
    });
    if ('speechSynthesis' in window) window.speechSynthesis.getVoices();

    $('btn-quick-model').addEventListener('click', () => {
      renderQuickPresets();
      $('model-sheet').classList.remove('hidden');
    });
    $('btn-close-model-sheet').addEventListener('click', () => $('model-sheet').classList.add('hidden'));
    $('btn-more-settings').addEventListener('click', () => {
      $('model-sheet').classList.add('hidden');
      switchTab('settings');
    });

    $('chat-form').addEventListener('submit', (e) => {
      e.preventDefault();
      sendChat();
    });
    $('chat-input').addEventListener('input', (e) => {
      e.target.style.height = 'auto';
      e.target.style.height = `${Math.min(e.target.scrollHeight, 120)}px`;
    });
    $('chat-input').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey && window.innerWidth >= 700) {
        e.preventDefault();
        sendChat();
      }
    });
    $('btn-voice').addEventListener('click', toggleVoice);
    $('btn-attach').addEventListener('click', () => $('file-input').click());
    $('file-input').addEventListener('change', (e) => { handleFiles(e.target.files); e.target.value = ''; });

    // Files & Shell
    $('btn-refresh-files').addEventListener('click', () => loadFiles(state.currentPath));
    $('btn-new-file').addEventListener('click', () => {
      $('editor-path').value = '';
      $('editor-content').value = '';
      $('file-editor-card').classList.remove('hidden');
      $('editor-path').focus();
    });
    $('btn-close-editor').addEventListener('click', () => $('file-editor-card').classList.add('hidden'));
    $('btn-save-file').addEventListener('click', async () => {
      const path = $('editor-path').value.trim();
      if (!path) return toast('اكتب اسم الملف أولاً');
      try {
        await api('/api/files/write', { method: 'POST', body: JSON.stringify({ path, content: $('editor-content').value }) });
        toast('تم حفظ الملف');
        loadFiles(state.currentPath);
      } catch (err) {
        toast(err.message);
      }
    });
    $('btn-delete-file').addEventListener('click', async () => {
      const path = $('editor-path').value.trim();
      if (!path) return;
      try {
        await api(`/api/files?path=${encodeURIComponent(path)}`, { method: 'DELETE' });
        $('file-editor-card').classList.add('hidden');
        toast('تم حذف الملف');
        loadFiles(state.currentPath);
      } catch (err) {
        toast(err.message);
      }
    });
    $('shell-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const cmd = $('shell-input').value.trim();
      if (!cmd) return;
      const out = $('shell-output');
      out.classList.remove('hidden');
      out.textContent = '$ ' + cmd + '\nجارٍ التنفيذ...';
      try {
        const res = await api('/api/shell', { method: 'POST', body: JSON.stringify({ command: cmd }) });
        out.textContent = `$ ${cmd}\n${res.stdout || ''}${res.stderr ? '\n[stderr]\n' + res.stderr : ''}\n[exit ${res.returncode}]`;
      } catch (err) {
        out.textContent = `Error: ${err.message}`;
      }
    });

    // Tasks & Memory subtabs
    document.querySelectorAll('.seg-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('.seg-btn').forEach((b) => b.classList.toggle('active', b === btn));
        $('subtab-tasks').classList.toggle('hidden', btn.dataset.subtab !== 'tasks');
        $('subtab-memory').classList.toggle('hidden', btn.dataset.subtab !== 'memory');
      });
    });
    $('task-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const title = $('task-title').value.trim();
      if (!title) return;
      await api('/api/tasks', { method: 'POST', body: JSON.stringify({ title, due_at: $('task-due').value || null }) });
      $('task-title').value = '';
      $('task-due').value = '';
      toast('تمت إضافة المهمة');
      loadTasks();
    });
    $('memory-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const content = $('memory-content').value.trim();
      if (!content) return;
      await api('/api/memories', { method: 'POST', body: JSON.stringify({ content, category: $('memory-category').value }) });
      $('memory-content').value = '';
      toast('تم الحفظ في الذاكرة');
      loadMemories();
    });

    // Automations
    $('webhook-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      try {
        await api('/api/webhooks', {
          method: 'POST',
          body: JSON.stringify({
            name: $('wh-name').value.trim(),
            method: $('wh-method').value,
            url: $('wh-url').value.trim(),
            description: $('wh-desc').value.trim(),
          }),
        });
        $('webhook-form').reset();
        toast('تم حفظ الويبهوك');
        loadAutomations();
      } catch (err) {
        toast(err.message);
      }
    });
    $('btn-refresh-notifs').addEventListener('click', loadAutomations);
    $('btn-tg-restart').addEventListener('click', async () => {
      const tg = await api('/api/telegram/restart', { method: 'POST' });
      updateTelegramCard(tg);
      toast('تم تحديث حالة البوت');
    });
    $('btn-goto-tg-settings').addEventListener('click', () => {
      switchTab('settings');
      setTimeout(() => $('tg-settings-block').scrollIntoView({ behavior: 'smooth' }), 100);
    });

    // Settings
    $('set-provider').addEventListener('change', (e) => {
      const p = state.presets[e.target.value] || {};
      $('set-provider-notes').textContent = p.notes || '';
      if (p.base_url !== undefined) $('set-base-url').value = p.base_url;
      if (p.default_model) $('set-model').value = p.default_model;
      renderRecommended(e.target.value);
    });
    $('btn-fetch-models').addEventListener('click', async () => {
      try {
        const prov = $('set-provider').value;
        const url = $('set-base-url').value.trim();
        const data = await api(`/api/providers/models?provider=${encodeURIComponent(prov)}&base_url=${encodeURIComponent(url)}`);
        const dl = $('models-datalist');
        dl.innerHTML = (data.models || []).map((m) => `<option value="${escapeHtml(m)}"></option>`).join('');
        toast(data.models.length ? `تم جلب ${data.models.length} موديل` : 'لم يتم العثور على موديلات (تأكد من السيرفر أو المفتاح)');
      } catch (err) {
        toast(err.message);
      }
    });
    $('btn-test-provider').addEventListener('click', async () => {
      const el = $('provider-test-result');
      el.textContent = 'جارٍ الاختبار...';
      try {
        const r = await api('/api/providers/test', { method: 'POST', body: JSON.stringify({
          provider: $('set-provider').value,
          base_url: $('set-base-url').value.trim(),
          model: $('set-model').value.trim(),
          api_key: $('set-api-key').value.trim(),
        }) });
        el.textContent = r.ok ? `متصل بنجاح (${r.model})` : r.error;
        el.style.color = r.ok ? 'var(--accent)' : 'var(--danger)';
      } catch (err) {
        el.textContent = err.message;
        el.style.color = 'var(--danger)';
      }
    });
    $('settings-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const patch = {
        provider: $('set-provider').value,
        base_url: $('set-base-url').value.trim(),
        model: $('set-model').value.trim(),
        agent_name: $('set-agent-name').value.trim() || 'رايق',
        max_steps: Number($('set-max-steps').value || 6),
        temperature: Number($('set-temp').value || 0.4),
        system_prompt: $('set-system-prompt').value,
        allow_shell: $('set-allow-shell').checked,
        allow_web: $('set-allow-web').checked,
        telegram_allowed_ids: $('set-tg-allowed').value.trim(),
        telegram_default_chat_id: $('set-tg-chat-id').value.trim(),
        facebook_page_id: $('set-fb-page-id').value.trim(),
      };
      if ($('set-api-key').value.trim()) patch.api_key = $('set-api-key').value.trim();
      if ($('set-tg-token').value.trim()) patch.telegram_bot_token = $('set-tg-token').value.trim();
      if ($('set-fb-token').value.trim()) patch.facebook_page_token = $('set-fb-token').value.trim();
      if ($('set-pin').value.trim()) {
        patch.agent_pin = $('set-pin').value.trim();
        state.pin = patch.agent_pin;
        localStorage.setItem('rayek_pin', state.pin);
      }
      try {
        state.settings = await api('/api/settings', { method: 'PUT', body: JSON.stringify(patch) });
        await loadSettings();
        toast('تم حفظ الإعدادات بنجاح');
      } catch (err) {
        toast(err.message);
      }
    });

    // PIN Gate
    $('pin-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const pin = $('pin-input').value.trim();
      try {
        const res = await fetch('/api/auth/verify', { method: 'POST', headers: { 'X-Agent-Pin': pin } });
        if (!res.ok) throw new Error('رمز غير صحيح');
        state.pin = pin;
        localStorage.setItem('rayek_pin', pin);
        $('pin-modal').classList.add('hidden');
        $('pin-error').classList.add('hidden');
        await boot();
      } catch (err) {
        $('pin-error').textContent = err.message;
        $('pin-error').classList.remove('hidden');
      }
    });

    // Close overlays on backdrop tap
    ['conv-drawer', 'model-sheet'].forEach((id) => {
      $(id).addEventListener('click', (e) => {
        if (e.target.id === id) $(id).classList.add('hidden');
      });
    });
  }

  async function boot() {
    try {
      const health = await fetch('/api/health').then((r) => r.json());
      if (health.pin_required && !state.pin) {
        $('pin-modal').classList.remove('hidden');
        return;
      }
      await loadSettings();
      await loadConversation(state.conversationId);
    } catch {
      renderWelcome();
    }
    if ('serviceWorker' in navigator) {
      let refreshing = false;
      navigator.serviceWorker.addEventListener('controllerchange', () => {
        if (refreshing) return;
        refreshing = true;
        window.location.reload();
      });
      navigator.serviceWorker.register('/sw.js?v=9', { updateViaCache: 'none' })
        .then((reg) => reg.update())
        .catch(() => {});
    }
  }

  bindEvents();
  boot();
})();
