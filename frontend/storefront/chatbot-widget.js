(() => {
  if (window.__vktChatWidgetLoaded) return;
  window.__vktChatWidgetLoaded = true;
  const API = "/api/v1";
  const style = document.createElement("style");
  style.textContent = `
    #vkt-chat-launch{position:fixed;right:22px;bottom:22px;z-index:90;border:0;border-radius:30px;padding:14px 20px;background:#8e174b;color:#fff;font-weight:700;box-shadow:0 8px 28px #18243a35}
    #vkt-chat-panel{display:none;position:fixed;right:22px;bottom:82px;z-index:91;width:min(370px,calc(100vw - 28px));height:min(540px,calc(100vh - 120px));background:#fffdf8;border:1px solid #e7d6bd;border-radius:18px;box-shadow:0 18px 60px #18243a35;overflow:hidden;flex-direction:column}
    #vkt-chat-panel.open{display:flex}#vkt-chat-head{background:#102b55;color:#fff;padding:14px 16px;display:flex;justify-content:space-between;align-items:center}
    #vkt-chat-head small{display:block;color:#f3cc78;font-size:11px}#vkt-chat-close{border:0;background:transparent;color:#fff;font-size:24px}
    #vkt-chat-log{padding:14px;overflow:auto;flex:1;display:flex;flex-direction:column;gap:10px}
    .vkt-chat-bubble{max-width:88%;padding:10px 12px;border-radius:13px;white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px;line-height:1.45}
    .vkt-chat-user{align-self:flex-end;background:#8e174b;color:#fff}.vkt-chat-assistant{align-self:flex-start;background:#f3e6d1;color:#18243a}
    #vkt-chat-form{display:flex;gap:7px;padding:12px;border-top:1px solid #e7d6bd}
    #vkt-chat-input{min-width:0;flex:1;border:1px solid #d7c4a7;border-radius:22px;padding:10px 13px}
    #vkt-chat-send{border:0;border-radius:22px;padding:0 16px;background:#8e174b;color:#fff;font-weight:700}
    #vkt-chat-send:disabled{opacity:.5}
    #vkt-chat-guidance{padding:0 14px 5px;color:#75624f;font-size:11px}#vkt-chat-disclaimer{padding:0 14px 10px;color:#8a7b6c;font-size:10px;line-height:1.35}
    #vkt-chat-input.vkt-chat-offtopic{border-color:#b42318;background:#fff5f4}
    @media(max-width:560px){#vkt-chat-launch{right:12px;bottom:12px}#vkt-chat-panel{right:10px;bottom:70px}}
  `;
  document.head.append(style);
  const launch = document.createElement("button");
  launch.id = "vkt-chat-launch"; launch.type = "button"; launch.textContent = "Chat with VKT";
  const panel = document.createElement("section");
  panel.id = "vkt-chat-panel";
  panel.innerHTML = '<div id="vkt-chat-head"><div><strong>VKT Store Assistant</strong><small>Products · Offers · Order help</small></div><button id="vkt-chat-close" aria-label="Close chat">×</button></div><div id="vkt-chat-log" aria-live="polite"><div class="vkt-chat-bubble vkt-chat-assistant">Vanakkam! How can I help you explore VKT collections today?</div></div><form id="vkt-chat-form"><input id="vkt-chat-input" maxlength="500" placeholder="Ask about VKT sarees, fabrics, prices or orders…" aria-label="Ask a VKT product or service question" autocomplete="off" required><button id="vkt-chat-send" type="submit">Send</button></form><div id="vkt-chat-guidance" aria-live="polite">VKT topics only · Maximum 15 words</div><div id="vkt-chat-disclaimer">AI-generated responses may occasionally be inaccurate. Verify product details, prices, offers and availability with VKT before purchase. Do not share personal or payment details.</div>';
  document.body.append(launch, panel);
  const log = panel.querySelector("#vkt-chat-log"), form = panel.querySelector("#vkt-chat-form");
  const input = panel.querySelector("#vkt-chat-input"), send = panel.querySelector("#vkt-chat-send");
  const history = [];
  let conversationId = "";
  try {
    conversationId = sessionStorage.getItem("vkt_chat_conversation_id") || "";
    if (!conversationId) {
      conversationId = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : ("vkt-" + Date.now() + "-" + Math.random().toString(36).slice(2));
      sessionStorage.setItem("vkt_chat_conversation_id", conversationId);
    }
  } catch (_) { conversationId = "vkt-" + Date.now(); }
  const guidance = panel.querySelector("#vkt-chat-guidance");
  const MAX_WORDS = 15;
  const wordCount = value => value.trim() ? value.trim().split(/\s+/).length : 0;
  const topicTerms = ["vkt","silk","saree","sari","salwar","kurti","dress","blouse","textile","fabric","cotton","kanchipuram","banarasi","handloom","weaving","colour","color","red","blue","green","pink","gold","maroon","wedding","bridal","bride","engagement","festival","function","party","occasion","gift","collection","product","price","budget","discount","offer","wholesale","retail","bulk","quantity","minimum order","stock","available","size","variant","delivery","shipping","courier","tracking","order","payment","refund","return","exchange","cancel","cart","checkout","purchase","buy","store","shop","address","contact","support","tryon","try-on","measurement","recommend","suggest","looking for","need","want","show me","compare","hi","hello","vanakkam","thanks","thank you","bye","help"];
  const followupTerms = ["it","that","this","those","them","more","cheaper","similar","another","yes","no","please","colour","color","price","size","available","show","recommend","budget"];
  const isVktRelated = value => {
    const text = value.trim().toLowerCase();
    const matches = (source, term) => {
      const escaped = term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      return new RegExp("\\b" + escaped + "\\b").test(source);
    };
    if (topicTerms.some(term => matches(text, term))) return true;
    const recent = history.map(item => item.content.toLowerCase()).join(" ");
    return text.split(/\s+/).length <= 8 && topicTerms.some(term => matches(recent, term)) &&
      text.split(/\s+/).some(term => followupTerms.includes(term));
  };
  const validateTopic = () => {
    const value = input.value.trim();
    const words = wordCount(value);
    const withinWordLimit = words <= MAX_WORDS;
    const valid = withinWordLimit && (!value || isVktRelated(value));
    input.classList.toggle("vkt-chat-offtopic", !valid);
    guidance.textContent = !withinWordLimit ? "Maximum 15 words per message (" + words + "/" + MAX_WORDS + "). Please shorten your question." : (valid ? "VKT topics only · Maximum 15 words" : "Please keep your message related to VKT products, collections, orders or store services.");
    send.disabled = !valid;
    return valid;
  };
  input.addEventListener("input", () => { const words = input.value.trim().split(/\s+/).filter(Boolean); if (words.length > MAX_WORDS) input.value = words.slice(0, MAX_WORDS).join(" "); validateTopic(); });
  const add = (role, text) => { const el = document.createElement("div"); el.className = "vkt-chat-bubble " + (role === "user" ? "vkt-chat-user" : "vkt-chat-assistant"); el.textContent = text; log.append(el); log.scrollTop = log.scrollHeight; };
  launch.addEventListener("click", () => { panel.classList.add("open"); input.focus(); });
  panel.querySelector("#vkt-chat-close").addEventListener("click", () => panel.classList.remove("open"));
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const message = input.value.trim(); if (!message || !validateTopic() || send.disabled) return;
    add("user", message); input.value = ""; send.disabled = true; send.textContent = "…";
    try {
      const token = localStorage.getItem("vkt_access_token") || "";
      const response = await fetch(API + "/chatbot/chat", {method:"POST",headers:{"Content-Type":"application/json",...(token?{Authorization:"Bearer "+token}:{})},body:JSON.stringify({message,history:history.slice(-8),conversation_id:conversationId})});
      const data = await response.json().catch(()=>({}));
      if (!response.ok) throw new Error(data.detail || "Chat is temporarily unavailable.");
      const answer = String(data.answer || "I could not find an answer. Please try again.");
      if (data.conversation_id) conversationId = data.conversation_id;
      add("assistant", answer); history.push({role:"user",content:message},{role:"assistant",content:answer});
      if (history.length > 8) history.splice(0, history.length - 8);
    } catch (error) { add("assistant", error.message || "Please try again in a moment."); }
    finally { send.disabled = false; send.textContent = "Send"; input.focus(); }
  });
  fetch(API + "/chatbot/status").then(r=>r.json()).then(status=>{ if(!status.enabled || !status.configured){launch.hidden=true;panel.remove();} }).catch(()=>{});

  // Customer dashboard polish: hide public navigation only for signed-in customers.
  const dashboardPolishStyle = document.createElement("style");
  dashboardPolishStyle.textContent = `
    body.vkt-customer-dashboard-active .head .nav,
    body.vkt-customer-dashboard-active .head #primaryNav { display:none !important; }
    #shop > h2, #shop .section-heading h2, #shop h2.vkt-section-title {
      font-size:clamp(25px,2.5vw,34px) !important; line-height:1.2 !important;
    }
    @media(max-width:700px){
      #shop > h2, #shop .section-heading h2, #shop h2.vkt-section-title { font-size:clamp(23px,6vw,29px) !important; }
    }
  `;
  document.head.append(dashboardPolishStyle);
  function polishCustomerDashboard() {
    const account = document.querySelector("#account");
    const signedIn = Boolean(localStorage.getItem("vkt_access_token")) &&
      account && getComputedStyle(account).display !== "none" && account.getClientRects().length > 0;
    document.body.classList.toggle("vkt-customer-dashboard-active", Boolean(signedIn));
    if (signedIn && account) {
      const walker = document.createTreeWalker(account, NodeFilter.SHOW_TEXT), nodes = [];
      while (walker.nextNode()) nodes.push(walker.currentNode);
      nodes.forEach(node => {
        if (/^\\s*Namaste\\b/i.test(node.nodeValue || "")) node.nodeValue = node.nodeValue.replace(/Namaste/ig, "Vanakkam!");
      });
    }
  }
  polishCustomerDashboard();
  const dashboardObserver = new MutationObserver(polishCustomerDashboard);
  dashboardObserver.observe(document.documentElement, {subtree:true,childList:true,attributes:true,attributeFilter:["class","style","hidden"]});
  window.addEventListener("storage", polishCustomerDashboard);
})();
