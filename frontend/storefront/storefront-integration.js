(() => {
const API='/api/v1', $=s=>document.querySelector(s), $$=(s,root=document)=>[...root.querySelectorAll(s)];
// Keep the sticky storefront header and its account trigger above hash-targeted
// sections and their positioned content. The delegated click handler below then
// receives the avatar click consistently on /, /#shop and /#contact.
if(!document.getElementById('vkt-storefront-header-interaction-fix')){
 const style=document.createElement('style');
 style.id='vkt-storefront-header-interaction-fix';
 style.textContent='.head{position:relative!important;top:auto!important;z-index:10!important;isolation:isolate!important;transform:none!important}.head .headmain,.head .tools{position:relative;z-index:1}.head .tools,.head .signin-tool{pointer-events:auto!important}.head .signin-tool{position:relative!important;z-index:2!important;touch-action:manipulation!important}';
 document.head.appendChild(style);
}

const isVktKioskSession=new URLSearchParams(location.search).get('vktKiosk')==='1';
let token=isVktKioskSession?(()=>{try{return sessionStorage.getItem('vkt_admin_handoff_token')||'';}catch(_){return '';}})():(localStorage.getItem('vkt_access_token')||''), products=[], categories=[];
let pendingGuestProductAction=null,reviewDeepLinkHandled=false;
let resendTimer=null,resendUntil=0;
function stopResendTimer(){
 if(resendTimer!==null){
  clearInterval(resendTimer);
  resendTimer=null;
 }
}


// VKT authenticated-session idle guard: 5 minutes idle + visible 15-second warning.
function installVktIdleGuard(){
 if(window.__vktIdleGuardInstalled||isVktKioskSession)return;
 window.__vktIdleGuardInstalled=true;
 const idleMs=5*60*1000,warningMs=15000;
 let last=Date.now(),warning=null,timer=null,remainingTimer=null;
 const closeWarning=()=>{if(warning){warning.remove();warning=null;}if(remainingTimer){clearInterval(remainingTimer);remainingTimer=null;}};
 const logout=()=>{closeWarning();token='';try{localStorage.removeItem('vkt_access_token');}catch(_){}setCustomerCatalogueMode(false);updateStorefrontAccountButton(null);window.location.replace('https://vktsilksandsarees.in/');};
 const showWarning=()=>{if(!token||warning)return;warning=document.createElement('div');warning.id='vkt-idle-warning';warning.setAttribute('role','alertdialog');warning.setAttribute('aria-live','assertive');warning.style.cssText='position:fixed;inset:0;z-index:2147483000;display:grid;place-items:center;padding:20px;background:#24131dcc;';warning.innerHTML='<div style="width:min(420px,100%);padding:26px;border-radius:18px;background:#fff;color:#402033;text-align:center;box-shadow:0 20px 70px #0005"><h2 style="margin:0 0 10px">Session timeout</h2><p>You have been inactive. You will be signed out in</p><strong id="vkt-idle-seconds" style="display:block;font-size:42px;color:#9b174d">15</strong><p>seconds.</p><button type="button" id="vkt-idle-stay" style="padding:12px 22px;border:0;border-radius:24px;background:#8e174b;color:#fff;font-weight:700;cursor:pointer">Stay signed in</button></div>';document.body.append(warning);warning.querySelector('#vkt-idle-stay').onclick=()=>{last=Date.now();closeWarning();};let left=15;remainingTimer=setInterval(()=>{left--;const node=warning?.querySelector('#vkt-idle-seconds');if(node)node.textContent=String(Math.max(0,left));if(left<=0)logout();},1000);};
 const tick=()=>{if(!token){closeWarning();return;}if(!warning&&Date.now()-last>=idleMs)showWarning();};
 ['pointerdown','keydown','mousemove','touchstart','scroll'].forEach(name=>document.addEventListener(name,()=>{if(!warning)last=Date.now();},{passive:true}));
 document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible'&&!warning)last=Date.now();});
 timer=setInterval(tick,500);
}

function syncStorefrontToken(){
 // The kiosk receives a privileged admin/staff token through the opener
 // postMessage handshake. Never replace it with the customer storefront
 // token (which may be empty or belong to a different account) on focus,
 // pageshow, or storage events.
 if(isVktKioskSession)return token;
 try{
  const stored=localStorage.getItem('vkt_access_token')||'';
  if(stored!==token)token=stored;
 }catch(_){}
 return token;
}
window.addEventListener('storage',event=>{
 if(event.key!=='vkt_access_token'&&event.key!==null)return;
 syncStorefrontToken();
 if(token){restoreStorefrontSession();refreshCartBadge();}
 else updateStorefrontAccountButton(null);
});
window.addEventListener('focus',syncStorefrontToken);
window.addEventListener('pageshow',syncStorefrontToken);
const vktSessionKey='vkt_activity_session';
let vktSessionId='';
try{
 vktSessionId=localStorage.getItem(vktSessionKey)||'';
 if(!/^[a-f0-9-]{32,64}$/i.test(vktSessionId)){
  vktSessionId=globalThis.crypto?.randomUUID?.()||('xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g,c=>{const r=Math.random()*16|0;return(c==='x'?r:(r&3|8)).toString(16);}));
  localStorage.setItem(vktSessionKey,vktSessionId);
 }
}catch(_){vktSessionId='';}
function vktPageKey(){
 const p=location.pathname.toLowerCase();
 if(p.includes('product'))return 'product';
 if(p.includes('cart')||location.hash==='#cart')return 'cart';
 if(p.includes('account')||location.hash==='#account')return 'account';
 if(p.includes('shop')||p.includes('collection'))return 'shop';
 return 'home';
}
function sendVktActivity(eventType='heartbeat',extra={}){
 if(!vktSessionId)return;
 const headers={'Content-Type':'application/json','X-VKT-Session':vktSessionId};
 if(token&&!isVktKioskSession)headers.Authorization='Bearer '+token;
 fetch(API+'/activity',{method:'POST',headers,keepalive:true,body:JSON.stringify({event_type:eventType,page_key:vktPageKey(),...extra})}).catch(()=>{});
}

const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const money=n=>new Intl.NumberFormat('en-IN',{style:'currency',currency:'INR'}).format(Number(n||0));
function apiErrorMessage(detail,status){
 if(Array.isArray(detail)){
  const labels={full_name:'Full name',email:'Email address',password:'Password',phone:'Mobile number',otp:'Verification code',new_password:'New password'};
  const issues=detail.map(item=>{
   const loc=Array.isArray(item.loc)?item.loc[item.loc.length-1]:'';
   const field=labels[loc]||String(loc||'Input');
   const msg=String(item.msg||'is invalid').replace(/^Value error,?\\s*/i,'');
   if(msg.toLowerCase().includes('field required'))return field+' is required.';
   if(msg.toLowerCase().includes('string should have at least'))return field+' is too short.';
   if(msg.toLowerCase().includes('string should have at most'))return field+' is too long.';
   if(msg.toLowerCase().includes('valid email'))return 'Enter a valid email address.';
   if(msg.toLowerCase().includes('string should match pattern'))return field+' must contain exactly 6 digits.';
   return field+': '+msg;
  });
  return issues.join(' ');
 }
 if(typeof detail==='string'&&detail.trim())return detail;
 if(status===422)return 'Please check the information entered and try again.';
 return 'Request failed ('+status+'). Please try again.';
}
async function api(path,opt={}){
 let h={'Content-Type':'application/json',...(opt.headers||{})};
 if(token)h.Authorization='Bearer '+token;
 let r=await fetch(API+path,{...opt,headers:h}),d=await r.json().catch(()=>({}));
 if(!r.ok){const error=new Error(apiErrorMessage(d.detail,r.status));error.status=r.status;throw error;}
 return d;
}
function note(m){if(typeof window.notify==='function')window.notify(m);else alert(m);}
function showActionToast(message){
 let toast=document.getElementById('vkt-action-toast');
 if(!toast){
  toast=document.createElement('div');toast.id='vkt-action-toast';toast.className='vkt-action-toast';
  toast.setAttribute('role','status');toast.setAttribute('aria-live','polite');
  document.body.append(toast);
 }
 if(toast._hideTimer)clearTimeout(toast._hideTimer);
 toast.textContent=message;toast.classList.add('is-visible');
 toast._hideTimer=setTimeout(()=>{toast.classList.remove('is-visible');},2000);
}
function confirmStoreAction(message){note(String(message||'Action confirmed.').replace(/\?$/, ''));return true;}

function setBusy(button,busy,label){
 if(!button)return;
 if(busy){
  if(!button.dataset.originalLabel)button.dataset.originalLabel=button.innerHTML;
  button.disabled=true;button.setAttribute('aria-busy','true');
  button.innerHTML='<span class="vkt-spinner" aria-hidden="true"></span><span>'+esc(label||'Please wait…')+'</span>';
 }else{
  button.disabled=false;button.removeAttribute('aria-busy');
  if(button.dataset.originalLabel){button.innerHTML=button.dataset.originalLabel;delete button.dataset.originalLabel;}
 }
}
function image(p){let x=(p.images||[]).find(i=>i.is_primary)||(p.images||[])[0];return x?(x.image_path.startsWith('/')||x.image_path.startsWith('http')?x.image_path:'/media/'+x.image_path):'';}
function cartImageUrl(path){if(!path)return '';return path.startsWith('/')||path.startsWith('http')?path:'/media/'+path;}
function updateCartBadge(count){const badge=$('#count');if(badge){badge.textContent=String(Math.max(0,Number(count)||0));badge.setAttribute('aria-label',String(count||0)+' items in cart');}const tool=$('.cart-tool');if(tool)tool.setAttribute('aria-label','Shopping cart, '+Math.max(0,Number(count)||0)+' items');}
async function refreshCartBadge(){if(!token){updateCartBadge(0);return;}try{const cart=await api('/cart');updateCartBadge((cart.items||[]).reduce((sum,item)=>sum+Number(item.quantity||0),0));}catch(_){}}
function updateWishlistBadge(count){const badge=$('#wishlist-count');if(badge){const value=Math.max(0,Number(count)||0);badge.textContent=String(value);badge.setAttribute('aria-label',value+' saved products');}const tool=$('.wishlist-tool');if(tool)tool.setAttribute('aria-label','Open your wishlist, '+Math.max(0,Number(count)||0)+' saved products');}
async function refreshWishlistBadge(){if(!token){updateWishlistBadge(0);return;}try{const items=await api('/wishlist');updateWishlistBadge(Array.isArray(items)?items.length:0);}catch(error){console.warn('[VKT] Could not refresh wishlist count:',error?.message||error);}}


let catalogueSkip=0,catalogueHasMore=true,catalogueLoading=false,catalogueObserver=null,catalogueSentinel=null,cataloguePage=0,catalogueScrollDirection=0,catalogueLastScrollY=window.scrollY||0,catalogueIgnoreScrollUntil=0;
window.addEventListener('scroll',()=>{if(Date.now()<catalogueIgnoreScrollUntil)return;const y=window.scrollY||0;catalogueScrollDirection=y>catalogueLastScrollY?1:y<catalogueLastScrollY?-1:catalogueScrollDirection;catalogueLastScrollY=y;},{passive:true});
function productPrice(p){return Number(p.campaign_price??p.sale_price??p.price??0);}
function productImages(p){return (p.images||[]).slice().sort((a,b)=>Number(Boolean(b.is_primary))-Number(Boolean(a.is_primary))).map(x=>x.image_path?(x.image_path.startsWith('/')||x.image_path.startsWith('http')?x.image_path:'/media/'+x.image_path):'').filter(Boolean);}
function catalogueQuery(){
 const q=new URLSearchParams({limit:'24',skip:String(catalogueSkip),sort:$('#vkt-sort')?.value||'newest'});
 const term=window.vktAiSearchTerms||$('#q')?.value.trim();if(term)q.set('q',term);
 const category=$('#vkt-filter-category')?.value||window.vktCategory||'';if(category)q.set('category',category);
 const min=$('#vkt-min-price')?.value,max=$('#vkt-max-price')?.value;
 if(min!==''&&min!=null)q.set('min_price',min);if(max!==''&&max!=null)q.set('max_price',max);
 return q;
}
function variantSelectionHTML(variants,detail=false,colourMedia=[],colourOptions=[]){
 const sleeves=variants.filter(v=>String(v.variant_type||"").trim().toLowerCase()==="sleeve length");
 const standard=variants.filter(v=>String(v.variant_type||"").trim().toLowerCase()!=="sleeve length");
 const isColourType=v=>["colour","color"].includes(String(v.variant_type||"").trim().toLowerCase());
 const isSizeType=v=>["size","sizes"].includes(String(v.variant_type||"").trim().toLowerCase());
 // Legacy catalogues store the colour name in variant_type and the size in variant_value.
 const groupedByColour=standard.filter(v=>!isColourType(v)&&!isSizeType(v));
 const explicitColourVariants=standard.filter(isColourType);
 const sizeVariants=standard.filter(isSizeType);
 const mediaColours=colourMedia.map(item=>String(item.colour||"").trim()).filter(Boolean);
 const configuredColours=colourOptions.map(item=>String(item.colour||"").trim()).filter(Boolean);
 const colourNames=[...new Set([...groupedByColour.map(v=>String(v.variant_type||"").trim()),...explicitColourVariants.map(v=>String(v.variant_value||"").trim()),...mediaColours,...configuredColours].filter(Boolean))];
 const hasColourPicker=colourNames.length>0&&(groupedByColour.length>0||explicitColourVariants.length>0||colourOptions.length>0||colourMedia.length>0);
 const colourOptionHtml=colourNames.map(name=>{
  const config=colourOptions.find(item=>String(item.colour||"").trim().toLowerCase()===name.toLowerCase());
  const colourVariant=explicitColourVariants.find(v=>String(v.variant_value||"").trim().toLowerCase()===name.toLowerCase());
  const unavailable=(config&&(config.is_available===false||Number(config.stock_quantity)<=0))||(colourVariant&&Number(colourVariant.stock_quantity)<=0);
  return '<option value="'+esc(name)+'" '+(colourVariant?'data-variant-id="'+Number(colourVariant.id)+'" ':'')+(unavailable?'disabled':'')+'>'+esc(name)+(unavailable?' — Out of stock':'')+'</option>';
 }).join('');
 const sizeSource=groupedByColour.length?groupedByColour:sizeVariants;
 const sizeOptions=sizeSource.map(v=>'<option value="'+Number(v.id)+'" data-colour="'+esc(groupedByColour.length?String(v.variant_type||""):"")+'" '+(Number(v.stock_quantity)<=0?'disabled':'')+'>'+esc(v.variant_value)+(Number(v.stock_quantity)<=0?' — Out of stock':'')+'</option>').join('');
 const showSize=sizeSource.length>0;
 const sleeveOptions=sleeves.map(v=>'<option value="'+Number(v.id)+'" '+(Number(v.stock_quantity)<=0?'disabled':'')+'>'+esc(v.variant_value)+(Number(v.stock_quantity)<=0?' — Out of stock':'')+'</option>').join('');
 const picker=(hasColourPicker||showSize)?'<div class="vkt-colour-size-picker">'+(hasColourPicker?'<label>Colour<select class="vkt-variant-colour"><option value="">Choose colour</option>'+colourOptionHtml+'</select></label>':'')+(showSize?'<label>'+(groupedByColour.length?'Size':'Size / variant')+'<select class="vkt-variant-size vkt-variant"><option value="">Choose '+(groupedByColour.length?'size':'size / variant')+'</option>'+sizeOptions+'</select></label>':'')+'</div>':'';
 return picker+(sleeves.length?'<div class="vkt-sleeve-picker"><div class="vkt-sleeve-heading"><span class="vkt-sleeve-title">Sleeve length</span><span class="vkt-sleeve-hint">Choose your preferred style</span></div><div class="vkt-sleeve-choices" role="group" aria-label="Choose sleeve length">'+sleeves.map(v=>'<button type="button" class="vkt-sleeve-choice" data-variant-id="'+Number(v.id)+'" '+(Number(v.stock_quantity)<=0?'disabled':'')+' aria-pressed="false"><span class="vkt-sleeve-choice-name">'+esc(v.variant_value)+'</span>'+(Number(v.stock_quantity)<=0?'<span class="vkt-sleeve-stock">Out of stock</span>':'<span class="vkt-sleeve-check" aria-hidden="true">✓</span>')+'</button>').join('')+'</div><select class="vkt-sleeve-variant" aria-label="Sleeve length" tabindex="-1"><option value="">Choose sleeve length</option>'+sleeveOptions+'</select></div>':'')+(detail?'<input type="hidden" id="vkt-detail-variant">':'');
}


const variantPromptStyle=document.createElement('style');
variantPromptStyle.textContent='.vkt-variant-selection-required{padding:12px!important;border:2px solid #a36b19!important;border-radius:12px!important;background:#fff8e9!important;animation:vkt-variant-pulse 1.2s ease-in-out 2}.vkt-variant-field-required{border:2px solid #b42318!important;background:#fff1f0!important;outline:2px solid #b4231833!important;outline-offset:1px;animation:vkt-variant-pulse 1.2s ease-in-out 2}.vkt-variant-field-required:focus{outline:3px solid #b4231866!important}.vkt-sleeve-picker.vkt-variant-selection-required .vkt-sleeve-choice:not(:disabled){border-color:#b42318!important;background:#fff1f0!important}.vkt-sleeve-picker.vkt-variant-selection-required .vkt-sleeve-choice.is-selected{background:#a00050!important;border-color:#a00050!important}@keyframes vkt-variant-pulse{50%{box-shadow:0 0 0 4px #a36b1922}}.vkt-sleeve-picker{display:block!important;margin:18px 0 8px!important;padding:16px!important;border:1px solid #e8d9bd!important;border-radius:16px!important;background:linear-gradient(135deg,#fffaf0,#f8eedc)!important}.vkt-sleeve-heading{display:flex;flex-direction:column;gap:4px;margin-bottom:12px}.vkt-sleeve-title{font-weight:700;color:#6d1838;font-size:1rem;letter-spacing:.02em}.vkt-sleeve-hint{font-size:.82rem;color:#887565}.vkt-sleeve-choices{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:9px}.vkt-sleeve-choice{position:relative;display:flex;align-items:center;justify-content:center;min-height:48px;padding:10px 12px;border:1px solid #d9c8aa;border-radius:12px;background:#fffdf8;color:#4c3440;font:inherit;font-size:.92rem;font-weight:600;cursor:pointer;transition:border-color .15s,background .15s,box-shadow .15s}.vkt-sleeve-choice .vkt-sleeve-check{display:none;margin-left:7px;color:#fff}.vkt-sleeve-choice.is-selected{border:2px solid #a00050;background:#a00050;color:#fff;box-shadow:0 3px 10px #a0005028}.vkt-sleeve-choice.is-selected .vkt-sleeve-check{display:inline}.vkt-sleeve-choice:disabled{opacity:.48;cursor:not-allowed;text-decoration:line-through}.vkt-sleeve-stock{display:block;font-size:.68rem;font-weight:400}.vkt-sleeve-variant{position:absolute!important;width:1px!important;height:1px!important;opacity:0!important;pointer-events:none!important}@media(max-width:420px){.vkt-sleeve-picker{padding:12px!important}.vkt-sleeve-choice{min-height:46px;padding:9px 7px;font-size:.84rem}}';
document.head.appendChild(variantPromptStyle);
function bindVariantSelection(root){
 const colour=root.querySelector('.vkt-variant-colour'),size=root.querySelector('.vkt-variant-size'),sleeve=root.querySelector('.vkt-sleeve-variant'),selected=root.querySelector('#vkt-detail-variant');
 const update=()=>{
  if(colour&&size){
   const c=colour.value,previous=size.value;
   Array.from(size.options).forEach((option,index)=>{
    if(index===0)return;
    const group=String(option.dataset.colour||"");
    const match=!group||group.toLowerCase()===String(c).toLowerCase();
    const productVariant=(root._vktVariants||[]).find(v=>String(v.id)===option.value);
    const inStock=productVariant?Number(productVariant.stock_quantity)>0:!option.disabled;
    option.hidden=!match;option.disabled=!match||!inStock;
   });
   if(!Array.from(size.options).some(o=>o.value===previous&&!o.hidden&&!o.disabled))size.value='';
  }
  const selectedColourOption=colour?.selectedOptions?.[0];
  if(selected)selected.value=sleeve?.value||size?.value||selectedColourOption?.dataset?.variantId||'';
 };
 root._vktVariants=root._vktVariants||[];
 colour?.addEventListener('change',update);size?.addEventListener('change',update);sleeve?.addEventListener('change',update);
 root.querySelectorAll('.vkt-sleeve-choice').forEach(button=>button.addEventListener('click',()=>{if(button.disabled)return;const wasSelected=button.classList.contains('is-selected');sleeve.value=wasSelected?'':button.dataset.variantId;root.querySelectorAll('.vkt-sleeve-choice').forEach(item=>{const active=!wasSelected&&item===button;item.classList.toggle('is-selected',active);item.setAttribute('aria-pressed',String(active));});sleeve.dispatchEvent(new Event('change',{bubbles:true}));}));
 update();
}

function productCard(p){
 const images=productImages(p),im=images[0]||'',price=productPrice(p),base=Number(p.campaign_base_price??p.retail_price??p.sale_price??p.price??0);
 const variants=p.variants||[],unavailable=variants.length?variants.every(v=>Number(v.stock_quantity)<=0):Number(p.stock_quantity)<=0;

 const wholesale=Number(p.wholesale_price||0),retail=Number(p.retail_price||p.sale_price||p.price||0),discount=Number(p.discount_amount||0);
  const campaignType=String(p.campaign_discount_type||'').toLowerCase(),campaignValue=Number(p.campaign_discount_value||0);
  const offerLabel=discount>0?(campaignType==='percentage'&&campaignValue>0?Math.round(campaignValue)+'% OFF':money(discount)+' OFF'):'';
  const offer=offerLabel?'<small class="vkt-offer-badge" aria-label="'+esc(offerLabel)+'">'+esc(offerLabel)+'</small>':'',bulk=p.bulk_min_quantity>0?'<small class="vkt-bulk-offer">Bulk offer: '+esc(p.bulk_min_quantity)+'+ units · '+(p.bulk_discount_type==='percentage'?esc(p.bulk_discount_value)+'% off':money(p.bulk_discount_value)+' off per unit')+'</small>':'';
  return '<article class="product" data-id="'+p.id+'"><button type="button" class="vkt-product-image-trigger" data-product-id="'+p.id+'" aria-label="View details for '+esc(p.name)+'">'+(im?'<img loading="lazy" src="'+esc(im)+'" alt="'+esc(p.name)+'" onerror="this.style.visibility=\'hidden\'">':'<div class="vkt-image-placeholder">VKT Collection</div>')+'</button><span class="vkt-product-category">'+esc(p.category||'VKT Collection')+'</span><h3>'+esc(p.name)+'</h3><p class="vkt-product-description">'+esc(p.description||'Crafted for comfort, elegance and timeless style.')+'</p><div class="vkt-price-row"><strong class="vkt-selected-price">'+money(price)+'</strong>'+(base>price?'<del>'+money(base)+'</del>':'')+offer+'</div><div class="vkt-pricing-options"><label>Pricing<select class="vkt-pricing-mode"><option value="retail">Retail</option>'+(wholesale>0?'<option value="wholesale">Bulk order</option>':'')+'</select></label><label>Quantity<input class="vkt-order-quantity" type="number" min="'+Number(p.retail_min_order_qty||1)+'" value="'+Number(p.retail_min_order_qty||1)+'" max="'+Number(p.stock_quantity||0)+'"></label></div>'+bulk+'<div class="vkt-product-actions"><button class="vkt-add" type="button" '+(unavailable?'disabled':'')+'>'+(unavailable?'Out of Stock':'Add to Cart')+'</button><button class="vkt-wish" type="button" aria-label="Add '+esc(p.name)+' to wishlist">♡</button></div></article>';
}
// Product-photo navigation: one capture listener, independent of inline handlers or card rebinding.
if(!window.__vktPhotoNavigationInstalled){
 window.__vktPhotoNavigationInstalled=true;
 document.addEventListener('click',function(event){
  const imageButton=event.target instanceof Element?event.target.closest('button.vkt-product-image-trigger'):null;
  if(!imageButton)return;
  event.preventDefault();
  event.stopPropagation();
  // Product-photo taps are gated for guests just like the product action
  // buttons. Keep the visitor on the landing page and open the login form.
  if(!syncStorefrontToken()){
   event.stopImmediatePropagation();
   login();
   return;
  }
  const card=imageButton.closest('.product[data-id]');
  const id=imageButton.getAttribute('data-product-id')||card?.getAttribute('data-id');
  const data=Array.isArray(products)?products:[];
  const item=data.find(product=>String(product.id)===String(id));
  if(!item){console.error('[VKT] Clicked product image has no matching product data:',id);return;}
  const viewer=document.getElementById('vkt-product-viewer');
  try{
   showProductDetails(item);
   const panel=document.getElementById('vkt-product-viewer');
   if(panel){
    panel.hidden=false;
    panel.style.setProperty('display','flex','important');
    panel.style.setProperty('visibility','visible','important');
    panel.style.setProperty('opacity','1','important');
    panel.style.setProperty('pointer-events','auto','important');
   }
  }catch(error){console.error('[VKT] Product detail open failed:',error);note('Could not open product details. Please refresh the page and try again.');}
 },true);
}
function bindProductCards(root){
 const scope=root||document;
 scope.querySelectorAll('.product[data-id]').forEach(card=>{
  const p=products.find(x=>Number(x.id)===Number(card.dataset.id));if(!p)return;
  const one=selector=>card.querySelector(selector);
  // Bind directly to each image button. This avoids relying on delegated events
  // from a catalogue wrapper that may be replaced by theme/pagination scripts.
  const imageTrigger=one('.vkt-product-image-trigger');
  if(imageTrigger&&!imageTrigger.dataset.vktDetailClickBound){
   imageTrigger.dataset.vktDetailClickBound='true';
   // Global capture handler above owns product image navigation.
  }
  if(card.dataset.vktActionsBound==='true')return;
  card.dataset.vktActionsBound='true';
  const pricing=one('.vkt-pricing-mode'),quantity=one('.vkt-order-quantity');
  pricing?.addEventListener('change',e=>{
   const mode=e.currentTarget.value;
   const price=mode==='wholesale'?Number(p.wholesale_price||p.price||0):Number(p.retail_price||p.sale_price||p.price||0);
   const target=one('.vkt-selected-price');if(target)target.textContent=money(price);
   const minimum=mode==='wholesale'?Number(p.wholesale_min_order_qty||1):Number(p.retail_min_order_qty||1);
   if(quantity){quantity.min=String(minimum);if(Number(quantity.value)<minimum)quantity.value=String(minimum);}
  });
  one('.vkt-add')?.addEventListener('click',e=>{
   e.preventDefault();e.stopPropagation();if(e.currentTarget.disabled)return;
   const mode=pricing?.value||'retail',qty=Math.max(1,Number(quantity?.value||1));
   // For guest visitors on the landing-page catalogue, open sign-in immediately
   // and retain the cart intent so it can be completed after successful login.
   if(requestGuestProductAction(p,'cart',{quantity:qty,pricingMode:mode}))return;
   if(!syncStorefrontToken()){login();return;}
   const minimum=mode==='wholesale'?Number(p.wholesale_min_order_qty||1):Number(p.retail_min_order_qty||1);
   if(qty<minimum){note('Minimum '+mode+' order quantity is '+minimum+'.');quantity?.focus();return;}
   if((p.variants||[]).length){
    showProductDetails(p);
    const picker=document.querySelector('#vkt-product-viewer .vkt-colour-size-picker');
    const colour=picker?.querySelector('.vkt-variant-colour');
    const size=picker?.querySelector('.vkt-variant-size');
    picker?.classList.add('vkt-variant-selection-required');
    note('Please choose the available colour and size, then tap Add to Cart.');
    (colour||size)?.focus();
    picker?.scrollIntoView({behavior:'smooth',block:'center'});
    return;
   }
   if(!confirmStoreAction('Add '+p.name+' to your cart?'))return;
   add(p,null,e.currentTarget,qty,mode);
  });
  one('.vkt-buy-now')?.addEventListener('click',async e=>{
   e.preventDefault();e.stopPropagation();if(e.currentTarget.disabled)return;if(!ensureLogin())return;
   if(!confirmStoreAction('Buy '+p.name+' now and proceed to checkout?'))return;
   const mode=pricing?.value||'retail',qty=Math.max(1,Number(quantity?.value||1));
   const minimum=mode==='wholesale'?Number(p.wholesale_min_order_qty||1):Number(p.retail_min_order_qty||1);
   if(qty<minimum){note('Minimum '+(mode==='wholesale'?'bulk':'retail')+' order quantity is '+minimum+'.');quantity?.focus();return;}
   if((p.variants||[]).length){showProductDetails(p);note('Choose a size or option in product details before continuing.');return;}
   if(await add(p,null,e.currentTarget,qty,mode))showCart();
  });
  one('.vkt-wish')?.addEventListener('click',e=>{
   e.preventDefault();e.stopPropagation();if(!ensureLogin())return;if(confirmStoreAction('Add '+p.name+' to your wishlist?'))wish(p,e.currentTarget);
  });
 });
}
async function showProductDetails(p){
 if(!p)return;
 // Refresh full product data so colour-specific media is available to the detail view and checkout.
 try{if(p.slug){const detail=await api('/products/'+encodeURIComponent(p.slug));if(detail&&Number(detail.id)===Number(p.id))p={...p,...detail};}}catch(error){console.warn('[VKT] Could not refresh product detail media:',error);}
 if(Array.isArray(products)){const productIndex=products.findIndex(item=>String(item.id)===String(p.id));if(productIndex>=0)products[productIndex]={...products[productIndex],...p};}
 // Activity tracking must never block the customer-facing product details.
 try{sendVktActivity('product_view',{product_id:Number(p.id)});}catch(error){console.warn('VKT product-view activity tracking failed',error);}
 let modal=document.getElementById('vkt-product-viewer');
 if(!modal){modal=document.createElement('div');modal.id='vkt-product-viewer';document.body.append(modal);}
 // Set the product context only after creating the viewer; on first open modal is null.
 modal.dataset.productId=String(p.id);
 const imgs=productImages(p),price=productPrice(p),variants=p.variants||[];
 const gallery=imgs.length?imgs.map(src=>'<img loading="lazy" src="'+esc(src)+'" alt="'+esc(p.name)+'">').join(''):'<p>Product images will be updated soon.</p>';
 const hasColourMedia=(p.colour_media||[]).length>0,hasColourOptions=(p.colour_options||[]).length>0;
 const options=(variants.length||hasColourMedia||hasColourOptions)?variantSelectionHTML(variants,true,p.colour_media||[],p.colour_options||[]):'';
 const waitlistVariants=variants.filter(v=>Number(v.stock_quantity)<=0);
 const waitlistAvailable=variants.length?waitlistVariants.length>0:Number(p.stock_quantity)<=0;
 const waitlistHTML=waitlistAvailable?'<form class="vkt-back-stock-form"><h4>Notify me when available</h4><p>Leave your email and we will send a one-time alert when this item is back in stock.</p>'+(variants.length?'<label>Choose unavailable option<select name="variant_id" required><option value="">Select size / variant</option>'+waitlistVariants.map(v=>'<option value="'+v.id+'">'+esc(v.variant_type+': '+v.variant_value)+'</option>').join('')+'</select></label>':'')+'<label>Email address<input name="email" type="email" maxlength="254" required placeholder="you@example.com" autocomplete="email"></label><label>Name (optional)<input name="customer_name" maxlength="180" autocomplete="name"></label><label>Mobile number (optional)<input name="phone" type="tel" maxlength="30" autocomplete="tel"></label><button type="submit" class="vkt-back-stock-submit">Notify me</button><span class="vkt-back-stock-message" role="status" aria-live="polite"></span></form>':'';
 const unavailable=variants.length?variants.every(v=>Number(v.stock_quantity)<=0):Number(p.stock_quantity)<=0;
 modal.innerHTML='<div class="vkt-detail-panel"><button type="button" class="vkt-detail-close" aria-label="Close">×</button><div class="vkt-detail-gallery">'+gallery+'</div><div class="vkt-detail-copy"><span class="vkt-product-category">'+esc(p.category||'VKT Collection')+'</span><h2>'+esc(p.name)+'</h2><div class="vkt-detail-price" id="vkt-detail-current-price">'+money(price)+'</div><div class="vkt-detail-pricing"><label>Pricing<select id="vkt-detail-pricing-mode"><option value="retail">Retail</option>'+(Number(p.wholesale_price||0)>0?'<option value="wholesale">Bulk order</option>':'')+'</select></label><label>Quantity<input id="vkt-detail-quantity" type="number" min="'+Number(p.retail_min_order_qty||1)+'" value="'+Number(p.retail_min_order_qty||1)+'" max="'+Number(p.stock_quantity||0)+'"></label></div><p>'+esc(p.description||'Discover the quality and craftsmanship of this VKT collection.')+'</p>'+options+'<p>Availability: '+(unavailable?'Currently out of stock':'In stock')+'</p><div class="vkt-detail-actions"><button type="button" class="vkt-add" '+(unavailable?'disabled':'')+'>Add to Cart</button><button type="button" class="vkt-buy-now" '+(unavailable?'disabled':'')+'>Buy Now</button><button type="button" class="vkt-wish">♡ Wishlist</button></div>'+(p.virtual_tryon_enabled===false?'':'<button type="button" class="vkt-tryon">✦ Virtual Try-On</button>')+waitlistHTML+'</div></div>';
 modal.hidden=false;modal.style.setProperty('display','flex','important');modal.setAttribute('role','dialog');modal.setAttribute('aria-modal','true');modal.setAttribute('aria-label',p.name+' product details');modal._vktVariants=variants;bindVariantSelection(modal);
 const colourPicker=modal.querySelector('.vkt-variant-colour'),galleryNode=modal.querySelector('.vkt-detail-gallery');
 const renderColourGallery=colour=>{if(!galleryNode)return;const key=String(colour||'').trim().toLocaleLowerCase();const media=(p.colour_media||[]).filter(item=>String(item.colour||'').trim().toLocaleLowerCase()===key).sort((a,b)=>Number(a.sort_order||0)-Number(b.sort_order||0));if(!key){galleryNode.innerHTML=imgs.length?imgs.map(src=>'<img loading="lazy" src="'+esc(src)+'" alt="'+esc(p.name)+'">').join(''):'<p>Product images will be updated soon.</p>';return;}if(!media.length){galleryNode.innerHTML='<p class="vkt-colour-media-empty">No images or videos uploaded for '+esc(colour)+'.</p>';return;}galleryNode.innerHTML=media.map(item=>{const path=String(item.media_path||'').trim();if(!path)return '';return item.media_type==='video'?'<video controls playsinline preload="metadata" src="'+esc(path)+'" aria-label="'+esc(p.name)+' '+esc(colour)+' product video"></video>':'<img loading="lazy" src="'+esc(path)+'" alt="'+esc(p.name)+' · '+esc(colour)+'" onerror="this.dataset.mediaError=\'true\';this.alt=\'Image unavailable\'">';}).join('')||'<p>Colour media is unavailable.</p>';};
 colourPicker?.addEventListener('change',()=>{renderColourGallery(colourPicker.value);const option=(p.colour_options||[]).find(item=>String(item.colour||'').trim().toLowerCase()===String(colourPicker.value||'').trim().toLowerCase());if(option&&option.is_available===false)note('This colour is currently unavailable.');else if(option&&Number(option.stock_quantity)<=0)note('This colour is out of stock.');});
 colourPicker?.addEventListener('input',()=>renderColourGallery(colourPicker.value));
 if(colourPicker?.value)renderColourGallery(colourPicker.value);else if((p.colour_options||[]).length===1)renderColourGallery(p.colour_options[0].colour);else if((p.colour_media||[]).length&&new Set(p.colour_media.map(item=>String(item.colour||'').trim().toLowerCase()).filter(Boolean)).size===1)renderColourGallery(p.colour_media[0].colour);
 modal.querySelector('.vkt-detail-close').onclick=()=>modal.style.display='none';
  galleryNode?.addEventListener('click',event=>{const img=event.target.closest('img');if(!img)return;event.preventDefault();let zoom=document.getElementById('vkt-image-zoom');if(!zoom){zoom=document.createElement('div');zoom.id='vkt-image-zoom';zoom.style.cssText='position:fixed;inset:0;z-index:2147482000;background:#160e12ed;display:grid;place-items:center;padding:24px;cursor:zoom-out';zoom.innerHTML='<button type="button" aria-label="Close image zoom" style="position:absolute;top:18px;right:22px;border:0;background:#fff;color:#4a1830;border-radius:50%;width:42px;height:42px;font-size:28px">×</button><img alt="Enlarged product image" style="max-width: min(96vw,1100px);max-height:90vh;object-fit:contain;border-radius:10px">';document.body.append(zoom);zoom.addEventListener('click',()=>zoom.remove());}zoom.querySelector('img').src=img.currentSrc||img.src;});
 modal.onclick=e=>{if(e.target===modal)modal.style.display='none';};
 const detailMode=modal.querySelector('#vkt-detail-pricing-mode'),detailQty=modal.querySelector('#vkt-detail-quantity'),detailPrice=modal.querySelector('#vkt-detail-current-price');
 const validateRequiredVariants=()=>{
  const sleevePicker=modal.querySelector('.vkt-sleeve-picker'),sleeve=modal.querySelector('.vkt-sleeve-variant');
  const picker=modal.querySelector('.vkt-colour-size-picker');
  const colour=picker?.querySelector('.vkt-variant-colour'),size=picker?.querySelector('.vkt-variant-size');
  // Use the actual enabled choices rendered to the customer. Product metadata can
  // omit colour_media/options or report a different variant type than the picker.
  const hasSelectableOption=field=>Boolean(field&&Array.from(field.options||[]).some(option=>String(option.value||'').trim()&&!option.disabled));
  const requiresColour=hasSelectableOption(colour);
  const requiresSize=hasSelectableOption(size);
  const requiresSleeve=hasSelectableOption(sleeve);
  const isValidSelection=field=>!hasSelectableOption(field)||Boolean(field.value&&Array.from(field.options||[]).some(option=>String(option.value)===String(field.value)&&!option.disabled));
  const missing=[];
  if(requiresColour&&!isValidSelection(colour))missing.push(colour);
  if(requiresSize&&!isValidSelection(size))missing.push(size);
  if(requiresSleeve&&!isValidSelection(sleeve))missing.push(sleeve);
  picker?.classList.toggle('vkt-variant-selection-required',missing.some(field=>field===colour||field===size));
  colour?.classList.toggle('vkt-variant-field-required',missing.includes(colour));
  size?.classList.toggle('vkt-variant-field-required',missing.includes(size));
  colour?.setAttribute('aria-invalid',String(missing.includes(colour)));
  size?.setAttribute('aria-invalid',String(missing.includes(size)));
  sleevePicker?.classList.toggle('vkt-variant-selection-required',missing.includes(sleeve));
  sleeve?.setAttribute('aria-invalid',String(missing.includes(sleeve)));
  if(missing.length){
   note('Please select an available colour, size or other required product option before continuing.');
   const first=missing[0]===sleeve?sleevePicker?.querySelector('.vkt-sleeve-choice:not(:disabled)'):missing[0];
   first?.focus?.();
   (missing[0]===sleeve?sleevePicker:picker)?.scrollIntoView({behavior:'smooth',block:'center'});
   return false;
  }
  return true;
 };
 const clearVariantPrompt=()=>{
  const picker=modal.querySelector('.vkt-colour-size-picker'),sleevePicker=modal.querySelector('.vkt-sleeve-picker');
  const colour=modal.querySelector('.vkt-variant-colour'),size=modal.querySelector('.vkt-variant-size'),sleeve=modal.querySelector('.vkt-sleeve-variant');
  const hasAvailableSleeve=variants.some(v=>String(v.variant_type||'').toLowerCase()==='sleeve length'&&Number(v.stock_quantity)>0);
  const hasAvailableStandard=variants.some(v=>String(v.variant_type||'').toLowerCase()!=='sleeve length'&&Number(v.stock_quantity)>0);
  const missingColour=Boolean(hasAvailableStandard&&colour&&!colour.value);
  const missingSize=Boolean(hasAvailableStandard&&size&&!size.value);
  const missingSleeve=Boolean(hasAvailableSleeve&&sleeve&&!sleeve.value);
  colour?.classList.toggle('vkt-variant-field-required',missingColour);
  size?.classList.toggle('vkt-variant-field-required',missingSize);
  colour?.setAttribute('aria-invalid',String(missingColour));
  size?.setAttribute('aria-invalid',String(missingSize));
  picker?.classList.toggle('vkt-variant-selection-required',missingColour||missingSize);
  sleevePicker?.classList.toggle('vkt-variant-selection-required',missingSleeve);
  sleeve?.setAttribute('aria-invalid',String(missingSleeve));
 };
 modal.querySelectorAll('.vkt-variant-colour,.vkt-variant-size,.vkt-sleeve-variant').forEach(field=>field.addEventListener('change',clearVariantPrompt));
 modal.querySelectorAll('.vkt-sleeve-choice').forEach(button=>button.addEventListener('click',clearVariantPrompt));

 detailMode?.addEventListener('change',()=>{const wholesaleMode=detailMode.value==='wholesale',nextPrice=wholesaleMode?Number(p.wholesale_price||p.price||0):Number(p.retail_price||p.sale_price||p.price||0),minimum=wholesaleMode?Number(p.wholesale_min_order_qty||1):Number(p.retail_min_order_qty||1);if(detailPrice)detailPrice.textContent=money(nextPrice);if(detailQty){detailQty.min=String(minimum);if(Number(detailQty.value)<minimum)detailQty.value=String(minimum);}});
 const readSelectedVariantId=()=>{
  const size=modal.querySelector('.vkt-variant-size');
  const sleeve=modal.querySelector('.vkt-sleeve-variant');
  const colour=modal.querySelector('.vkt-variant-colour');
  const selectedValue=String(sleeve?.value||size?.value||colour?.selectedOptions?.[0]?.dataset?.variantId||'').trim();
  const variantId=selectedValue?Number(selectedValue):null;
  if(variantId!==null&&!Number.isInteger(variantId))return null;
  const matching=(p.variants||[]).find(v=>Number(v.id)===variantId);
  if(variantId!==null&&(!matching||Number(matching.stock_quantity)<=0)){
   note('That option is no longer available. Please choose another available variant.');
   return null;
  }
  return variantId;
 };
 const readSelectedVariantLabel=(variantId,selectedColour='')=>{
  const selected=String(modal.querySelector('.vkt-sleeve-variant')?.selectedOptions?.[0]?.textContent||modal.querySelector('.vkt-variant-size')?.selectedOptions?.[0]?.textContent||'').trim();
  const matching=(p.variants||[]).find(v=>Number(v.id)===Number(variantId));
  if(!matching)return selected;
  const type=String(matching.variant_type||'').trim(),value=String(matching.variant_value||selected).trim();
  // Some catalogues use the colour name itself (e.g. "Green") as variant_type
  // to group size values. In that case the actual selected variant is the size.
  if(selectedColour&&type.toLowerCase()===String(selectedColour).trim().toLowerCase())return 'Size: '+value;
  if(['colour','color'].includes(type.toLowerCase()))return selectedColour?'':'Colour: '+value;
  return (type||'Size')+': '+value;
 };
 modal.querySelector('.vkt-add')?.addEventListener('click',async e=>{const mode=detailMode?.value||'retail',qty=Math.max(1,Number(detailQty?.value||1)),minimum=mode==='wholesale'?Number(p.wholesale_min_order_qty||1):Number(p.retail_min_order_qty||1);if(qty<minimum){note('Minimum '+(mode==='wholesale'?'bulk':'retail')+' order quantity is '+minimum+'.');detailQty?.focus();return;}if(!validateRequiredVariants())return;const variantId=readSelectedVariantId(),selectedColour=String(modal.querySelector('.vkt-variant-colour')?.value||'').trim(),selectedVariantLabel=variantId?readSelectedVariantLabel(variantId,selectedColour):'';if((p.variants||[]).length&&variantId===null){note('Please choose an available size or variant before adding this product.');return;}if(requestGuestProductAction(p,'cart',{variantId,selectedColour,quantity:qty,pricingMode:mode}))return;if(await add(p,variantId,e.currentTarget,qty,mode,selectedColour,selectedVariantLabel)){showActionToast('Added to cart');}});
 modal.querySelector('.vkt-buy-now')?.addEventListener('click',async e=>{const mode=detailMode?.value||'retail',qty=Math.max(1,Number(detailQty?.value||1)),minimum=mode==='wholesale'?Number(p.wholesale_min_order_qty||1):Number(p.retail_min_order_qty||1);if(qty<minimum){note('Minimum '+(mode==='wholesale'?'bulk':'retail')+' order quantity is '+minimum+'.');detailQty?.focus();return;}if(!validateRequiredVariants())return;const variantId=readSelectedVariantId(),selectedColour=String(modal.querySelector('.vkt-variant-colour')?.value||'').trim();if((p.variants||[]).length&&variantId===null){note('Please choose an available size or variant before continuing.');return;}if(requestGuestProductAction(p,'buy',{variantId,selectedColour,quantity:qty,pricingMode:mode}))return;const selectedVariantLabel=variantId?readSelectedVariantLabel(variantId,selectedColour):'';if(await add(p,variantId,e.currentTarget,qty,mode,selectedColour,selectedVariantLabel)){modal.style.display='none';modal.setAttribute('aria-hidden','true');await showCheckout();}});
 modal.querySelector('.vkt-wish')?.addEventListener('click',e=>{if(requestGuestProductAction(p,'wishlist'))return;if(confirmStoreAction('Add '+p.name+' to your wishlist?'))wish(p,e.currentTarget);});
 modal.querySelector('.vkt-tryon')?.addEventListener('click',()=>{if(!validateRequiredVariants())return;const selector=modal.querySelector('#vkt-detail-variant'),variantId=selector?.value?Number(selector.value):null;if(variants.length&&!variantId){const picker=modal.querySelector('.vkt-colour-size-picker')||selector;picker?.classList.add('vkt-variant-selection-required');note('Please select the required size and colour options before starting Virtual Try-On.');selector?.focus();picker?.scrollIntoView({behavior:'smooth',block:'center'});return;}if(requestGuestProductAction(p,'tryon',{variantId}))return;if(!confirmStoreAction('Start Virtual Try-On for '+p.name+'?'))return;modal.style.display='none';modal.setAttribute('aria-hidden','true');tryOn(p,variantId);});
 const waitlistForm=modal.querySelector('.vkt-back-stock-form');
 waitlistForm?.addEventListener('submit',async event=>{
  event.preventDefault();const button=waitlistForm.querySelector('button[type="submit"]'),message=waitlistForm.querySelector('.vkt-back-stock-message');
  button.disabled=true;message.textContent='Submitting…';
  try{
   const fd=new FormData(waitlistForm),payload={email:String(fd.get('email')||''),customer_name:String(fd.get('customer_name')||''),phone:String(fd.get('phone')||'')};
   if(fd.get('variant_id'))payload.variant_id=Number(fd.get('variant_id'));
   const result=await api('/products/'+p.id+'/back-in-stock',{method:'POST',body:JSON.stringify(payload)});
   message.textContent=result.message||'You are subscribed for a back-in-stock email.';waitlistForm.reset();
  }catch(error){message.textContent=error.message;}
  finally{button.disabled=false;}
 });
 loadProductReviews(p,modal);
}
async function loadProductReviews(product,modal){
 const host=document.createElement('section');host.className='vkt-product-reviews';host.id='vkt-product-reviews';
 host.innerHTML='<div class="vkt-review-heading"><h3>Customer reviews</h3><p>Loading verified customer feedback…</p></div>';
 modal.querySelector('.vkt-detail-copy')?.append(host);
 try{
  const data=await api('/products/'+product.id+'/reviews');
  if(!modal.isConnected||modal.querySelector('#vkt-product-reviews')!==host)return;
  const average=Number(data.average_rating||0),stars='★'.repeat(Math.round(average))+'☆'.repeat(5-Math.round(average));
  const reviews=(data.items||[]).map(item=>'<article class="vkt-product-review"><div class="vkt-review-stars" aria-label="'+item.rating+' out of 5 stars">'+'★'.repeat(item.rating)+'☆'.repeat(5-item.rating)+'</div><strong>'+esc(item.title||'Verified customer review')+'</strong><p>'+esc(item.body)+'</p><small>'+esc(item.customer_name)+' · Verified purchase · '+esc(new Date(item.created_at).toLocaleDateString('en-IN'))+'</small></article>').join('');
  host.innerHTML='<div class="vkt-review-heading"><div><h3>Customer reviews</h3><p><strong>'+average.toFixed(1)+'/5</strong> · '+stars+' · '+data.review_count+' review'+(data.review_count===1?'':'s')+'</p></div></div>'+(reviews||'<p class="vkt-review-empty">No approved reviews yet. Be the first verified customer to share your experience.</p>')+
   '<form class="vkt-review-form" id="vkt-review-form"><h4>Write a review</h4><p>Customers can review after placing a COD order or completing online payment. No need to wait for delivery. Reviews appear after approval.</p><label>Rating<select name="rating" required><option value="">Choose rating</option><option value="5">★★★★★ · Excellent</option><option value="4">★★★★☆ · Very good</option><option value="3">★★★☆☆ · Good</option><option value="2">★★☆☆☆ · Fair</option><option value="1">★☆☆☆☆ · Poor</option></select></label><label>Review title<input name="title" maxlength="140" placeholder="Summarise your experience"></label><label>Your review<textarea name="body" minlength="10" maxlength="3000" required rows="4" placeholder="Share details about the fabric, quality, fit and delivery…"></textarea></label><button type="submit" class="vkt-review-submit">Submit review</button><span class="vkt-review-message" role="status" aria-live="polite"></span></form>';
  const form=host.querySelector('#vkt-review-form');
  form.onsubmit=async event=>{
   event.preventDefault();const button=form.querySelector('button[type="submit"]'),message=form.querySelector('.vkt-review-message');
   button.disabled=true;message.textContent='Submitting…';
   try{
    const fd=new FormData(form),result=await api('/products/'+product.id+'/reviews',{method:'POST',body:JSON.stringify({rating:Number(fd.get('rating')),title:String(fd.get('title')||''),body:String(fd.get('body')||'')})});
    message.textContent=result.message||'Your review has been submitted for approval.';form.reset();
   }catch(error){message.textContent=error.message;}
   finally{button.disabled=false;}
  };
 }catch(error){host.innerHTML='<div class="vkt-review-heading"><h3>Customer reviews</h3><p>Reviews are temporarily unavailable. Please try again later.</p></div>';}
}
async function load(reset=true,direction=1){
 if(catalogueLoading)return;
 const targetPage=reset?0:Math.max(0,cataloguePage+direction);
 if(!reset&&direction>0&&!catalogueHasMore)return;
 if(!reset&&direction<0&&cataloguePage<=0)return;
 catalogueLoading=true;
 const grid=$('#shop .products'),count=$('#vkt-result-count');
 if(!grid){catalogueLoading=false;return;}
 const ensureControls=()=>{
  let top=document.getElementById('vkt-product-set-top'),topSentinel=document.getElementById('vkt-product-set-top-sentinel');
  let bottom=document.getElementById('vkt-product-set-bottom'),bottomSentinel=document.getElementById('vkt-product-set-bottom-sentinel');
  if(!top){top=document.createElement('div');top.id='vkt-product-set-top';top.className='vkt-product-set-nav vkt-product-set-nav-top';grid.before(top);}
  if(!topSentinel){topSentinel=document.createElement('div');topSentinel.id='vkt-product-set-top-sentinel';topSentinel.className='vkt-product-set-sentinel';top.before(topSentinel);}
  if(!bottomSentinel){bottomSentinel=document.createElement('div');bottomSentinel.id='vkt-product-set-bottom-sentinel';bottomSentinel.className='vkt-product-set-sentinel';grid.after(bottomSentinel);}
  if(!bottom){bottom=document.createElement('div');bottom.id='vkt-product-set-bottom';bottom.className='vkt-product-set-nav vkt-product-set-nav-bottom';bottomSentinel.after(bottom);}
  top.innerHTML='<button type="button" class="vkt-product-set-arrow" data-product-set-prev aria-label="Load previous product set">↑ <span>Previous set</span></button><span class="vkt-product-set-status" data-product-set-status></span>';
  bottom.innerHTML='<span class="vkt-product-set-status" data-product-set-status></span><button type="button" class="vkt-product-set-arrow" data-product-set-next aria-label="Load next product set"><span>Next set</span> ↓</button>';
  top.querySelector('[data-product-set-prev]').onclick=()=>load(false,-1);
  bottom.querySelector('[data-product-set-next]').onclick=()=>load(false,1);
  return {top,topSentinel,bottom,bottomSentinel};
 };
 const controls=ensureControls();
 try{
  catalogueSkip=targetPage*24;
  const batch=await api('/products?'+catalogueQuery());
  if(!Array.isArray(batch))throw Error('Catalogue response was not valid.');
  if(!reset&&direction>0&&!batch.length){catalogueHasMore=false;throw Object.assign(new Error('You have viewed all available products.'),{silent:true});}
  if(!batch.length&&targetPage>0){catalogueHasMore=false;throw Object.assign(new Error('You have viewed all available products.'),{silent:true});}
  products=batch;
  cataloguePage=targetPage;
  catalogueHasMore=batch.length===24;
  const renderedCards=products.map(product=>{
   try{return productCard(product);}
   catch(error){console.error('VKT product card render failed for product '+String(product?.id??'unknown'),error);return '';}
  }).filter(Boolean);
  grid.innerHTML=renderedCards.length?renderedCards.join(''):(products.length?'<p role="status">Some products could not be displayed. Please refresh or contact VKT support.</p>':'<p>No products match these filters. Try changing your search or price range.</p>');
  bindProductCards(grid);
  if(reset)handleReviewDeepLink();
  const label='Set '+(cataloguePage+1)+' · '+products.length+' product'+(products.length===1?'':'s');
  if(count)count.textContent=label+(catalogueHasMore?' · Scroll down for the next set':' · End of collection');
  document.querySelectorAll('[data-product-set-status]').forEach(el=>el.textContent=label);
  const previous=controls.top.querySelector('[data-product-set-prev]'),next=controls.bottom.querySelector('[data-product-set-next]');
  previous.disabled=cataloguePage===0;
  next.disabled=!catalogueHasMore;
  if(catalogueObserver){catalogueObserver.disconnect();catalogueObserver=null;}
  if('IntersectionObserver' in window){
   catalogueObserver=new IntersectionObserver(entries=>{
    if(catalogueLoading||Date.now()<catalogueIgnoreScrollUntil)return;
    for(const entry of entries){
     if(!entry.isIntersecting)continue;
     if(entry.target.id==='vkt-product-set-top-sentinel'&&catalogueScrollDirection<0&&cataloguePage>0){load(false,-1);break;}
     if(entry.target.id==='vkt-product-set-bottom-sentinel'&&catalogueScrollDirection>0&&catalogueHasMore){load(false,1);break;}
    }
   },{root:null,rootMargin:'100px 0px',threshold:0});
   catalogueObserver.observe(controls.topSentinel);
   catalogueObserver.observe(controls.bottomSentinel);
  }
  if(!reset){
   catalogueIgnoreScrollUntil=Date.now()+650;
   if(direction>0){const y=grid.getBoundingClientRect().top+window.scrollY-88;window.scrollTo({top:Math.max(0,y),behavior:'auto'});}
   else{const y=grid.getBoundingClientRect().bottom+window.scrollY-window.innerHeight+56;window.scrollTo({top:Math.max(0,y),behavior:'auto'});}
   catalogueLastScrollY=window.scrollY||0;
   catalogueScrollDirection=0;
  }else if(cataloguePage===0){
   catalogueIgnoreScrollUntil=Date.now()+350;
   catalogueScrollDirection=0;
  }
 }catch(e){
  if(!e.silent){if(count)count.textContent='Catalogue could not be loaded';note('Unable to load catalogue: '+e.message);}
  else{
   const next=controls.bottom.querySelector('[data-product-set-next]');if(next)next.disabled=true;
   document.querySelectorAll('[data-product-set-status]').forEach(el=>el.textContent='End of collection');
   if(count)count.textContent='End of collection';
  }
 }finally{catalogueLoading=false;}
}
async function loadCategories(){
 const configured=["Handloom Sarees","Cotton Sarees","Silk Cotton Sarees","Soft Silk Sarees","Original Silk Sarees","Venkatagiri Silk Sarees","Gadwal Silk Sarees","Pure Silk Sarees","Bridal Silk Sarees","Fancy Sarees","Mulmul Sarees","Hand Printed Sarees","Banarasi Silk Sarees","Surat Sarees","Jaipur Cotton Sarees","Khadi Sarees","Chudidhar and Materials","Salwar Materials","Stitched Salwars","Aari Work Blouses","Stitched and Semi-Stitched","Cotton Blouses","Ajrakh Printed Shirts","9 Yards and 10 Yards Sarees","Pochampalli Sarees"];
 let serverCategories=[];
 try{serverCategories=await api('/products/categories');}catch(e){serverCategories=[];}
 const names=[...new Set([...configured,...(Array.isArray(serverCategories)?serverCategories.map(c=>String(c.name||c).trim()).filter(Boolean):[])])];
 categories=names.map(name=>({name}));
 const select=$('#vkt-filter-category');
 if(select){const current=select.value;select.innerHTML='<option value="">All collections</option>'+categories.map(c=>'<option value="'+esc(c.name)+'">'+esc(c.name)+'</option>').join('');select.value=current;}
 $$('.cat').forEach(b=>b.addEventListener('click',()=>{
  const label=(b.dataset.filter||b.textContent).trim().toLowerCase();
  const match=categories.find(c=>String(c.name).trim().toLowerCase()===label);
  window.vktCategory=match?match.name:'';
  const filter=$('#vkt-filter-category');if(filter)filter.value=window.vktCategory;
  load(true);
 }));
}
function updateStorefrontAccountButton(user){
 const signedIn=!!token;
 const headerCart=document.querySelector('.headmain .cart-tool');
 const headerWishlist=document.querySelector('.headmain .wishlist-tool');
 const signInButton=document.querySelector('.headmain .signin-tool');
 const avatarButton=document.querySelector('.headmain .customer-avatar-tool');
 const tools=document.querySelector('.headmain .tools');
 let signOutButton=document.querySelector('.headmain .signout-tool');
 if(!signOutButton&&tools){
  signOutButton=document.createElement('button');
  signOutButton.type='button';signOutButton.className='tool signout-tool';
  signOutButton.setAttribute('aria-label','Sign out of your account');
  signOutButton.innerHTML='<i aria-hidden="true">↪</i><span>Sign Out</span>';
  const menuToggle=tools.querySelector('.menu-toggle');
  tools.insertBefore(signOutButton,menuToggle||null);
 }
 for(const [element,visible] of [[headerCart,signedIn],[headerWishlist,signedIn],[avatarButton,signedIn],[signInButton,!signedIn],[signOutButton,signedIn]]){
  if(!element)continue;
  element.hidden=!visible;element.setAttribute('aria-hidden',visible?'false':'true');element.tabIndex=visible?0:-1;
 }
 if(avatarButton){
  avatarButton.setAttribute('aria-expanded','false');
  avatarButton.setAttribute('aria-label','Open your customer account');
  avatarButton.title='My Account';
 }
 const oldMenu=document.getElementById('vkt-profile-menu');if(oldMenu)oldMenu.remove();
 if(signedIn)refreshWishlistBadge();else updateWishlistBadge(0);
}

function performStorefrontSignOut(){
 token='';user=null;
 try{localStorage.removeItem('vkt_access_token');}catch(_){}
 try{sessionStorage.removeItem('vkt_admin_handoff_token');}catch(_){}
 setCustomerCatalogueMode(false);updateStorefrontAccountButton(null);hideModal('account');
 const menu=document.getElementById('vkt-profile-menu');if(menu)menu.hidden=true;
}

async function restoreStorefrontSession(){
 if(!token){updateStorefrontAccountButton(null);return;}
 try{
  const response=await fetch(API+'/auth/me',{headers:{Authorization:'Bearer '+token}});
  if(response.status===401||response.status===403){token='';localStorage.removeItem('vkt_access_token');updateStorefrontAccountButton(null);return;}
  if(!response.ok)return;
  const user=await response.json();updateStorefrontAccountButton(user);
 }catch(_){/* Keep the stored session during temporary network failures. */}
}
function setCustomerCatalogueMode(enabled){
 document.body.classList.toggle('vkt-customer-catalogue-mode',Boolean(enabled));
 if(enabled){
  document.querySelector('main')?.setAttribute('data-vkt-customer-view','catalogue');
 }else{
  document.querySelector('main')?.removeAttribute('data-vkt-customer-view');
 }
}
async function openCustomerShoppingDashboard(authenticatedUser){
 const shop=$('#shop');
 if(!shop)throw new Error('The VKT product catalogue is unavailable.');
 let profile=authenticatedUser||{};
 try{profile=await api('/account/profile');}catch(_){}
 updateStorefrontAccountButton(profile);
 setCustomerCatalogueMode(true);
 hideModal('account');
 let banner=document.getElementById('vkt-customer-shopping-dashboard');
 if(!banner){
  banner=document.createElement('section');banner.id='vkt-customer-shopping-dashboard';
  banner.className='vkt-customer-dashboard';
  shop.insertBefore(banner,shop.firstChild);
 }
 const displayName=String(profile.full_name||authenticatedUser?.full_name||'VKT Customer');
 banner.innerHTML='<div class="vkt-customer-dashboard-welcome"><span>WELCOME TO VKT</span><h2>Namaste, '+esc(displayName)+'</h2><p>Explore our latest sarees, clothing and collections.</p></div><div class="vkt-customer-dashboard-actions"><button type="button" data-customer-area="orders">My Orders</button><button type="button" data-customer-area="addresses">Addresses</button><button type="button" data-customer-area="wishlist">Wishlist</button><button type="button" data-customer-area="profile">My Profile</button></div>';
 banner.querySelectorAll('[data-customer-area]').forEach(button=>button.addEventListener('click',async()=>{
  try{await openAccount();document.querySelector('#account [data-tab="'+button.dataset.customerArea+'"]')?.click();}
  catch(error){note(error.message||'Unable to open your account.');}
 }));
 if(!products.length)await load(true);
 else if(!document.querySelector('#shop .product[data-id]'))await load(true);
 shop.scrollIntoView({behavior:'smooth',block:'start'});
 note('Welcome to VKT. Your shopping dashboard is ready.');
}
function login(){
 // Keep the OTP timer cleanup local to the auth flow so modal re-renders never depend on an outer binding.
 const clearAuthResendTimer=()=>{if(resendTimer!==null){clearInterval(resendTimer);resendTimer=null;}};
 const box=$('#account .modal');if(!box){note('Account sign-in is unavailable.');return;}
 const authStyleId='vkt-auth-floating-label-style';
 if(!document.getElementById(authStyleId)){
  const style=document.createElement('style');style.id=authStyleId;
  style.textContent='.vkt-auth-field{display:block;position:relative;margin:8px 0 11px;padding-top:4px}.vkt-auth-field input{box-sizing:border-box;width:100%;min-height:48px;padding:19px 48px 8px 13px;border:1px solid #dfd2c2;border-radius:10px;background:#fff;color:#3f2632;font:inherit;outline:none}.vkt-auth-field>span{position:absolute;left:13px;top:28px;transform:translateY(-50%);line-height:1.2;color:#806f68;pointer-events:none;transition:all .16s ease;font-size:14px}.vkt-auth-field input:focus{border-color:#7b294b;box-shadow:0 0 0 2px rgba(123,41,75,.10)}.vkt-auth-field input:focus+span,.vkt-auth-field input:not(:placeholder-shown)+span{top:0;left:10px;transform:none;padding:0 4px;background:#fff;color:#702344;font-size:11px}.vkt-auth-field .vkt-password-toggle{position:absolute;right:8px;top:12px;display:flex;align-items:center;justify-content:center;width:34px;height:34px;padding:0;border:0;border-radius:7px;background:transparent;color:#702344;cursor:pointer;z-index:2}.vkt-auth-field .vkt-password-toggle:focus-visible{outline:2px solid #702344;outline-offset:2px}.vkt-auth-field .vkt-password-toggle svg{width:20px;height:20px;display:block}.vkt-auth-field .vkt-password-feedback{display:block;margin:8px 0 0;font-size:12px;line-height:1.45}.vkt-terms-consent{display:grid!important;grid-template-columns:18px minmax(0,1fr);align-items:center;column-gap:9px;width:100%;margin:12px 0!important;font-size:13px;line-height:1.45;text-align:left}.vkt-terms-consent input{display:block!important;width:18px!important;min-width:18px;height:18px;max-width:18px;margin:0!important;accent-color:#702344;justify-self:start}.vkt-terms-consent a{color:#702344;text-decoration:underline;font-weight:600}.vkt-terms-consent span{display:block;min-width:0;text-align:left}.vkt-auth-field input:-webkit-autofill+span{top:1px;left:10px;padding:0 4px;background:#fff;font-size:11px}';
  document.head.appendChild(style);
 }
 const values={full_name:'',phone:'',email:'',password:'',otp:'',new_password:''};
 let mode='login';
 const render=()=>{
  // Re-rendering the auth modal must stop the previous OTP countdown before
  // replacing its DOM; otherwise resend controls can be left bound to detached nodes.
  clearAuthResendTimer();
  const reg=mode==='register'||mode==='register_verify';
  const verify=mode==='register_verify'||mode==='reset_verify';
  const reset=mode==='forgot'||mode==='reset_verify';
  const title=reg?'Create Account':reset?'Reset Password':'My Account';
  const passwordField=mode==='login'?'<label class="vkt-auth-field"><input name="password" type="password" placeholder=" " required minlength="8" maxlength="12" autocomplete="current-password"><span>Password</span></label>':mode==='register'?'<label class="vkt-auth-field"><input name="password" type="password" placeholder=" " required minlength="8" maxlength="12" autocomplete="new-password" data-password-live><span>Password</span><small class="vkt-password-feedback" data-password-feedback aria-live="polite">Use 8–12 characters with uppercase, lowercase, a number and a special character.</small></label>':mode==='reset_verify'?'<label class="vkt-auth-field"><input name="new_password" type="password" placeholder=" " required minlength="8" maxlength="12" autocomplete="new-password" data-password-live><span>New password</span><small class="vkt-password-feedback" data-password-feedback aria-live="polite">Use 8–12 characters with uppercase, lowercase, a number and a special character.</small></label>':'';
  const emailField='<label class="vkt-auth-field"><input name="email" type="email" placeholder=" " required maxlength="254" autocomplete="email"><span>Email address</span></label>';
  const otpField=verify?'<label class="vkt-auth-field"><input name="otp" placeholder=" " inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" minlength="6" maxlength="6" required><span>Email verification code</span><small>Enter the 6-digit code sent to your email. It expires in 10 minutes.</small></label>':'';
  box.innerHTML='<button class="x" onclick="hideModal(\'account\')">×</button><div class="vkt-modal-brand"><img src="/assets/images/vkt-brand-logo.webp" alt="VKT Silks &amp; Sarees"><strong>VKT Silks &amp; Sarees</strong></div><h2>'+title+'</h2><form id="vkt-auth">'+(mode==='register'?'<label class="vkt-auth-field"><input name="full_name" placeholder=" " required minlength="2" maxlength="180" autocomplete="name"><span>Full name</span></label><label class="vkt-auth-field"><input name="phone" placeholder=" " type="tel" required maxlength="30" autocomplete="tel"><span>Mobile number</span></label>':'')+emailField+passwordField+otpField+(mode==='register'?'<label class="vkt-terms-consent"><input type="checkbox" name="accept_terms" value="yes" checked required><span>I have read and agree to the <a href="https://vktsilksandsarees.in/terms_and_conditions.html" target="_blank" rel="noopener noreferrer">VKT Silks &amp; Sarees Terms &amp; Conditions</a>.</span></label>':'')+'<button class="btn" type="submit">'+(mode==='login'?'Sign In':mode==='register'?'Send verification code':mode==='register_verify'?'Verify & Create Account':mode==='forgot'?'Send reset code':'Update Password')+'</button></form><p id="vkt-auth-message" role="status" aria-live="polite">'+(verify?'Enter the 6-digit code sent to your email.':'')+'</p><p id="vkt-auth-links">'+(mode==='login'?'<button type="button" class="vkt-auth-link" data-auth-action="forgot">Forgot password?</button><span>·</span><button type="button" class="vkt-auth-link" data-auth-action="switch">Create an account</button>':reg?'<button type="button" class="vkt-auth-link" data-auth-action="switch">Already registered? Sign in</button>':reset?'<button type="button" class="vkt-auth-link" data-auth-action="switch">Back to sign in</button>':'')+'</p>';
  const form=$('#vkt-auth');
  form.querySelectorAll('input[type="password"]').forEach(input=>{
   const field=input.closest('.vkt-auth-field');if(!field||field.querySelector('.vkt-password-toggle'))return;
   const toggle=document.createElement('button');toggle.type='button';toggle.className='vkt-password-toggle';toggle.setAttribute('aria-label','Show password');toggle.setAttribute('aria-pressed','false');
   const eye='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></svg>';
   const eyeOff='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m3 3 18 18M10.6 10.6a2 2 0 0 0 2.8 2.8"/><path d="M9.9 5.2A10.8 10.8 0 0 1 12 5c6.4 0 10 7 10 7a16 16 0 0 1-3.1 3.9M6.2 6.2C3.5 8 2 12 2 12s3.6 7 10 7c1.1 0 2.1-.2 3-.5"/></svg>';
   toggle.innerHTML=eye;toggle.addEventListener('click',()=>{
    const reveal=input.type==='password';input.type=reveal?'text':'password';toggle.innerHTML=reveal?eyeOff:eye;toggle.setAttribute('aria-label',reveal?'Hide password':'Show password');toggle.setAttribute('aria-pressed',String(reveal));input.focus();
   });
   field.appendChild(toggle);
  });
  if(verify){
   if(!resendUntil)resendUntil=Date.now()+90000;
   form.insertAdjacentHTML('afterend','<div class="vkt-otp-resend"><span data-otp-countdown aria-live="polite">You can resend the code in 90 seconds.</span><button type="button" class="vkt-auth-link" data-otp-resend disabled>Resend OTP</button></div>');
   const countdown=form.parentElement.querySelector('[data-otp-countdown]');
   const resendButton=form.parentElement.querySelector('[data-otp-resend]');
   const updateCountdown=()=>{
    const remaining=Math.max(0,Math.ceil((resendUntil-Date.now())/1000));
    countdown.textContent=remaining>0?'Resend available in '+remaining+' seconds.':'Didn’t receive the email?';
    resendButton.disabled=remaining>0;
    if(remaining===0)clearAuthResendTimer();
   };
   updateCountdown();
   resendTimer=setInterval(updateCountdown,1000);
   resendButton.addEventListener('click',async()=>{
    if(resendButton.disabled)return;
    resendButton.disabled=true;resendButton.textContent='Sending…';
    try{
     if(mode==='register_verify'){
      await api('/auth/register/request-otp',{method:'POST',body:JSON.stringify({full_name:values.full_name,phone:values.phone||null,email:values.email,password:values.password})});
     }else{
      await api('/auth/password/forgot',{method:'POST',body:JSON.stringify({email:values.email})});
     }
     resendUntil=Date.now()+90000;
     countdown.textContent='Resend available in 90 seconds.';
     $('#vkt-auth-message').textContent='If the address is eligible, a new verification code has been sent.';
    }catch(error){
     $('#vkt-auth-message').textContent=error.message||'Unable to resend the verification code.';
     updateCountdown();
    }finally{resendButton.textContent='Resend OTP';}
   });
  }
  const livePassword=form.querySelector('[data-password-live]');
  if(livePassword){
   const feedback=form.querySelector('[data-password-feedback]');
   const validatePassword=()=>{
    const value=livePassword.value,missing=[];
    if(value.length<8)missing.push('at least 8 characters');
    if(value.length>12)missing.push('no more than 12 characters');
    if(!/[A-Z]/.test(value))missing.push('one uppercase letter');
    if(!/[a-z]/.test(value))missing.push('one lowercase letter');
    if(!/[0-9]/.test(value))missing.push('one number');
    if(!/[^A-Za-z0-9]/.test(value))missing.push('one special character');
    feedback.textContent=missing.length?'Missing: '+missing.join(', ')+'.':'Requirement met';
    feedback.classList.toggle('is-valid',missing.length===0);
    feedback.classList.toggle('is-invalid',missing.length>0&&value.length>0);
   };
   livePassword.addEventListener('input',validatePassword);
   validatePassword();
  }
  for(const key of ['full_name','phone','email','password','otp','new_password']){const input=form.elements.namedItem(key);if(input&&values[key])input.value=values[key];}
  form.onsubmit=async e=>{
   e.preventDefault();
   const data=Object.fromEntries(new FormData(form));Object.assign(values,data);
   const message=$('#vkt-auth-message'),submit=form.querySelector('button[type="submit"]');
   const busyLabel=mode==='register'?'Sending verification code…':mode==='register_verify'?'Verifying code…':mode==='forgot'?'Sending reset code…':mode==='reset_verify'?'Updating password…':'Signing in…';
   setBusy(submit,true,busyLabel);message.textContent='Please wait while we securely process your request.';
   try{
    if(mode==='login'){
     const d=await api('/auth/login',{method:'POST',body:JSON.stringify({email:values.email,password:values.password})});
     if(d.user?.role!=='customer'){
      if(!['super_admin','admin','staff'].includes(d.user?.role))throw new Error('This account does not have access to the administration portal.');
      try{sessionStorage.setItem('vkt_admin_handoff_token',d.access_token);}catch(_){throw new Error('Unable to securely open the administration portal. Please enable session storage and try again.');}
      window.location.assign('/admin/');
      return;
     }
     token=d.access_token;localStorage.setItem('vkt_access_token',token);updateStorefrontAccountButton(d.user);await openCustomerShoppingDashboard(d.user);await completeGuestProductAction();return;
    }
    if(mode==='register'){
     await api('/auth/register/request-otp',{method:'POST',body:JSON.stringify({full_name:values.full_name,phone:values.phone||null,email:values.email,password:values.password})});
     mode='register_verify';resendUntil=Date.now()+90000;render();return;
    }
    if(mode==='register_verify'){
     const d=await api('/auth/register/verify',{method:'POST',body:JSON.stringify({full_name:values.full_name,phone:values.phone||null,email:values.email,password:values.password,otp:values.otp})});
     token=d.access_token;localStorage.setItem('vkt_access_token',token);updateStorefrontAccountButton(d.user);await openCustomerShoppingDashboard(d.user);await completeGuestProductAction();return;
    }
    if(mode==='forgot'){
     await api('/auth/password/forgot',{method:'POST',body:JSON.stringify({email:values.email})});
     mode='reset_verify';resendUntil=Date.now()+90000;render();return;
    }
    if(mode==='reset_verify'){
     await api('/auth/password/reset',{method:'POST',body:JSON.stringify({email:values.email,otp:values.otp,new_password:values.new_password})});
     mode='login';values.password='';values.otp='';values.new_password='';render();
     $('#vkt-auth-message').textContent='Password updated successfully. Please sign in with your new password.';return;
    }
   }catch(x){message.textContent=x.message||'Unable to complete this request.';}
   finally{if(submit.isConnected)setBusy(submit,false);}
  };
  box.querySelectorAll('[data-auth-action]').forEach(control=>control.addEventListener('click',e=>{
   e.preventDefault();e.stopPropagation();
   if(control.dataset.authAction==='switch'){clearAuthResendTimer();resendUntil=0;mode=mode==='login'?'register':'login';values.password='';values.otp='';values.new_password='';render();}
   else if(control.dataset.authAction==='forgot'){clearAuthResendTimer();resendUntil=0;mode='forgot';values.password='';values.otp='';values.new_password='';render();}
  }));
 };
 render();
 // Re-open the account overlay from a clean visible state every time Sign In is
 // requested. A previous close can leave stale hidden/inline state on the overlay
 // in some browser navigation and modal-dismiss paths.
 const accountOverlay=document.getElementById('account');
 if(accountOverlay){
  accountOverlay.hidden=false;
  accountOverlay.removeAttribute('aria-hidden');
  accountOverlay.style.removeProperty('display');
  accountOverlay.style.removeProperty('visibility');
  accountOverlay.classList.remove('closing','is-hidden');
  accountOverlay.classList.add('show');
  accountOverlay.style.pointerEvents='auto';
 }
 if(typeof window.showModal==='function')window.showModal('account');
 const emailInput=box.querySelector('#vkt-auth input[name="email"]');
 if(emailInput)requestAnimationFrame(()=>{if(accountOverlay?.classList.contains('show'))emailInput.focus({preventScroll:true});});
}
async function showCustomerOrder(orderId,box){
 const panel=box.querySelector('[data-panel="orders"]');if(!panel)return;
 panel.innerHTML='<h3>Order details</h3><p>Loading order information…</p>';
 try{
  const order=await api('/orders/'+orderId);
  const steps=['placed','confirmed','processing','shipped','delivered'];
  const labels={placed:'Order placed',confirmed:'Confirmed',processing:'Being prepared',shipped:'Shipped',delivered:'Delivered',cancelled:'Cancelled',pending_payment:'Awaiting payment',payment_review:'Payment review'};
  const current=order.status||'placed',terminal=current==='cancelled'||current==='payment_review';
  const currentIndex=steps.indexOf(current);
  const timeline=terminal?'<p class="vkt-order-alert">'+esc(labels[current]||current.replaceAll('_',' '))+'</p>':steps.map((s,i)=>'<div class="vkt-track-step '+(i<=currentIndex?'done':'')+'"><span></span><small>'+labels[s]+'</small></div>').join('');
  const items=(order.items||[]).map(i=>'<div class="vkt-account-card"><div><strong>'+esc(i.product_name||'Product')+'</strong><small>'+esc(i.variant||'')+' · Qty '+Number(i.quantity||0)+'</small></div><strong>'+money(i.line_total||0)+'</strong></div>').join('');
  const address=order.shipping_address||{};
  const shipment=order.shipment||null;
  const shipmentHtml=shipment?'<h4>Shipment tracking</h4><p>'+esc(shipment.courier_name||'Courier')+' · '+esc(shipment.awb_number||'Tracking number pending')+'</p>'+(shipment.tracking_url?'<p><a href="'+esc(shipment.tracking_url)+'" target="_blank" rel="noopener">Open courier tracking</a></p>':'')+'<div class="vkt-order-timeline">'+(shipment.events||[]).map(e=>'<div class="vkt-track-step done"><span></span><small>'+esc(e.description||e.status)+' · '+esc(e.location||'')+' · '+esc(e.event_time?new Date(e.event_time).toLocaleString():'')+'</small></div>').join('')+'</div>':'<h4>Shipment tracking</h4><p>Shipment details will appear here once your order is dispatched.</p>';
  const addressText=[address.full_name,address.phone,address.address_line1,address.address_line2,address.city,address.state,address.postal_code,address.country].filter(Boolean).join(', ');
  panel.innerHTML='<button type="button" class="vkt-back-orders">← Back to orders</button><div class="vkt-order-detail-head"><h3>Order '+esc(order.order_number||('#'+order.id))+'</h3><strong>'+money(order.grand_total||0)+'</strong></div><p class="vkt-order-meta">Placed '+esc(order.created_at?new Date(order.created_at).toLocaleString():'')+' · '+esc(order.payment_method||'')+' · Payment: <b>'+esc(order.payment_status||'pending')+'</b></p><h4>Order progress</h4><div class="vkt-order-timeline">'+timeline+'</div><h4>Items</h4>'+items+'<div class="vkt-order-totals"><p>Subtotal <b>'+money(order.subtotal||0)+'</b></p><p>Discount <b>−'+money(order.discount_total||0)+'</b></p><p>GST <b>'+money(order.tax_total||0)+'</b></p><p>Delivery <b>'+money(order.shipping_fee||0)+'</b></p><p>Total <b>'+money(order.grand_total||0)+'</b></p></div><h4>Delivery address</h4><p>'+esc(addressText||'No address details available.')+'</p>'+shipmentHtml+(order.customer_notes?'<h4>Order notes</h4><p>'+esc(order.customer_notes)+'</p>':'');
  panel.querySelector('.vkt-back-orders').onclick=()=>showCustomerDashboard(userFromAccountBox(box));
 }catch(e){panel.innerHTML='<h3>Order details</h3><p class="vkt-account-empty">'+esc(e.message||'Unable to load order details.')+'</p><button type="button" class="vkt-back-orders">Back to orders</button>';panel.querySelector('.vkt-back-orders').onclick=()=>showCustomerDashboard(userFromAccountBox(box));}
}
function userFromAccountBox(box){return {full_name:box.querySelector('.vkt-account-head h2')?.textContent||'VKT Customer',email:box.querySelector('.vkt-account-head p')?.textContent||''};}

// White customer account workspace across every dashboard panel.
if(!document.getElementById('vkt-customer-dashboard-white')){const st=document.createElement('style');st.id='vkt-customer-dashboard-white';st.textContent='#account .modal:has(.vkt-account-nav),#account .vkt-account-section,#account .vkt-account-section>div,#account .vkt-account-card,#account .vkt-order-date-filter,#account .vkt-support-help,#account .vkt-support-layout form{background:#fff!important;color:#392735}#account .vkt-account-section{border-color:#eee!important}#account .vkt-account-card{border:1px solid #eee!important}';document.head.append(st);}

async function showCustomerDashboard(user){
 const overlay=$('#account'),box=$('#account .modal');if(!box)return;
 overlay?.classList.add('vkt-page-overlay');
 showModal('account');box.innerHTML='<button class="x" onclick="hideModal(\'account\')">×</button><h2>My VKT Account</h2><p>Loading your account…</p>';
 try{
  const [profile,orders,addresses,wishlist,payments,accountActivity,tryonHistory]=await Promise.all([api('/account/profile'),api('/orders'),api('/account/addresses'),api('/wishlist'),api('/account/payments/page?page=1&limit=10'),api('/account/notifications'),api('/virtual-tryon/history?limit=20')]);
  updateStorefrontAccountButton(profile);
  const safeOrders=Array.isArray(orders)?orders:[],safeAddresses=Array.isArray(addresses)?addresses:[],safeWishlist=Array.isArray(wishlist)?wishlist:[],safePayments=Array.isArray(payments?.items)?payments.items:(Array.isArray(payments)?payments:[]),allAccountNotifications=Array.isArray(accountActivity?.notifications)?accountActivity.notifications:[],classifyCustomerNotification=x=>{const type=String(x?.type||'').toLowerCase();if(type==='support_issue_raised'||type.startsWith('support_issue_')||type.startsWith('issue_'))return 'issue';if(type.startsWith('order_')||type.includes('order_status')||type==='order_created'||type==='order_updated')return 'order';if(type.startsWith('product_notification')||type.startsWith('product_update')||type.startsWith('product_available')||type.startsWith('product_back_in_stock')||type.startsWith('back_in_stock')||type.startsWith('price_drop')||type.startsWith('new_product'))return 'product';return null;},safeNotifications=allAccountNotifications.filter(x=>classifyCustomerNotification(x)),safeMessages=Array.isArray(accountActivity?.messages)?accountActivity.messages:[],safeIssues=safeNotifications.filter(x=>classifyCustomerNotification(x)==='issue'),safeTryonHistory=Array.isArray(tryonHistory?.items)?tryonHistory.items:[];
  let ordersPage=0;const ordersPageSize=10;let ordersFromDate="",ordersToDate="";
  const filteredOrders=()=>safeOrders.filter(order=>{const raw=order.created_at;if(!raw)return !ordersFromDate&&!ordersToDate;const date=new Date(raw);if(Number.isNaN(date.getTime()))return false;const day=date.getFullYear()+"-"+String(date.getMonth()+1).padStart(2,"0")+"-"+String(date.getDate()).padStart(2,"0");return (!ordersFromDate||day>=ordersFromDate)&&(!ordersToDate||day<=ordersToDate);});
  const renderOrderRows=()=>{const matchingOrders=filteredOrders(),pageOrders=matchingOrders.slice(ordersPage*ordersPageSize,(ordersPage+1)*ordersPageSize);return pageOrders.length?pageOrders.map(o=>'<article class="vkt-account-card vkt-order-card"><div><strong>Order '+esc(o.order_number||('#'+o.id))+'</strong><small>'+esc((o.status||'placed').replaceAll('_',' '))+' · '+esc(o.payment_method||'')+' · Payment: '+esc(o.payment_status||'pending')+'</small><small>'+esc(o.created_at?new Date(o.created_at).toLocaleString():'')+'</small></div><div class="vkt-order-side"><strong>'+money(o.grand_total||0)+'</strong><button type="button" class="vkt-order-details" data-order-id="'+Number(o.id)+'">Track order</button></div></article>').join('') :'<p class="vkt-account-empty">'+(ordersFromDate||ordersToDate?'No orders found for the selected date range.':'You have not placed any orders yet.')+'</p>';};
  const orderRows=renderOrderRows();
  const orderPagination='<div class="vkt-order-pagination"'+(safeOrders.length>ordersPageSize?'':' hidden')+'><button type="button" class="vkt-order-page-prev" aria-label="Previous orders" title="Previous orders" disabled><svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="m15 18-6-6 6-6"/></svg></button><span class="vkt-order-page-info" aria-live="polite">Page 1 of '+Math.max(1,Math.ceil(safeOrders.length/ordersPageSize))+'</span><button type="button" class="vkt-order-page-next" aria-label="Next orders" title="Next orders"'+(safeOrders.length>ordersPageSize?'':' disabled')+'><svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="m9 18 6-6-6-6"/></svg></button></div>';
  const wishlistRows=safeWishlist.length?safeWishlist.map(w=>{
   const productId=Number(w.product_id||w.id||0),product=products.find(p=>Number(p.id)===productId)||w.product||{},image=w.image_url||w.image_path||w.image||w.primary_image||product.image_url||product.image_path||product.image||product.primary_image||'';
   const variants=Array.isArray(product.variants)?product.variants:(Array.isArray(w.variants)?w.variants:[]);
   const variantOptions=variants.length?'<label class="vkt-wishlist-variant-label">Choose option<select class="vkt-wishlist-variant" data-product-id="'+productId+'"><option value="">Select size / variant</option>'+variants.map(v=>'<option value="'+Number(v.id)+'">'+esc(v.name||v.label||v.size||v.color||('Option '+v.id))+'</option>').join('')+'</select></label>':'';
   const stock=product.stock_quantity??w.stock_quantity;
   return '<article class="vkt-account-card vkt-wishlist-account-card" data-wishlist-product="'+productId+'">'+(image?'<img class="vkt-account-wishlist-image" src="'+esc(image)+'" alt="'+esc(w.name||product.name||'VKT product')+'" loading="lazy">':'<div class="vkt-account-wishlist-placeholder">VKT<br>Collection</div>')+'<div class="vkt-account-wishlist-info"><strong>'+esc(w.name||product.name||'Saved product')+'</strong><small>'+money(w.price||product.retail_price||product.price||0)+'</small>'+variantOptions+'<label class="vkt-wishlist-quantity-label">Quantity<input class="vkt-wishlist-quantity" type="number" min="1" max="'+(stock!=null?Math.max(1,Number(stock)):999)+'" value="1"></label><div class="vkt-wishlist-actions"><button type="button" class="vkt-wishlist-move" data-product-id="'+productId+'">Move to Cart</button><button type="button" class="vkt-wishlist-buy" data-product-id="'+productId+'">Buy Now</button><button type="button" class="vkt-wishlist-edit" data-product-id="'+productId+'">Remove</button></div></div></article>';
  }).join(''):'<p class="vkt-account-empty">Your wishlist is empty. It syncs to your account on every device when you sign in.</p>';
  const tryonRows=safeTryonHistory.length?safeTryonHistory.map(job=>'<article class="vkt-account-card vkt-tryon-history-card"><div class="vkt-tryon-history-meta"><strong>'+esc(job.product_name||'VKT collection')+'</strong><small>'+esc(String(job.status||'queued').replaceAll('_',' '))+' · '+esc(job.created_at?new Date(job.created_at).toLocaleString():'')+'</small><button type="button" class="vkt-tryon-delete" data-job-id="'+Number(job.job_id)+'">Delete history</button></div><div class="vkt-tryon-history-images">'+(job.input_available?'<figure><img loading="lazy" data-tryon-src="'+esc(job.input_url)+'" alt="Your uploaded photograph"><figcaption>Your photo</figcaption></figure>':'<div class="vkt-tryon-image-placeholder">Uploaded photo unavailable</div>')+(job.result_available?'<figure><img loading="lazy" data-tryon-src="'+esc(job.result_url)+'" alt="Generated VKT virtual try-on result"><figcaption>Generated result</figcaption></figure>':'<div class="vkt-tryon-image-placeholder">'+(job.status==='completed'?'Result unavailable':job.status==='failed'?'Try-On failed':'Result processing…')+'</div>')+'</div></article>').join(''):'<p class="vkt-account-empty">Your Virtual Try-On history will appear here after your first try-on.</p>';
  box.innerHTML='<button class="x" onclick="hideModal(\'account\')">×</button><div class="vkt-account-topbar"><div class="vkt-modal-brand"><img src="/assets/images/vkt-brand-logo.webp" alt="VKT Silks &amp; Sarees"><strong>VKT Silks &amp; Sarees</strong></div><div class="vkt-account-head"><span>WELCOME BACK</span><h2>'+esc(profile.full_name||user?.full_name||'VKT Customer')+'</h2><p>'+esc(profile.email||user?.email||'')+'</p></div></div><nav class="vkt-account-nav"><button type="button" data-tab="orders" class="active">My Orders ('+safeOrders.length+')</button><button type="button" data-tab="addresses">Addresses ('+safeAddresses.length+')</button><button type="button" data-tab="wishlist">Wishlist ('+safeWishlist.length+')</button><button type="button" data-tab="tryon">Try-On History ('+safeTryonHistory.length+')</button><button type="button" data-tab="profile">My Profile</button><button type="button" data-tab="payments">Payment History</button><button type="button" data-tab="support">Help &amp; Support</button><button type="button" data-tab="notifications">Notifications ('+safeNotifications.length+')</button><button type="button" data-tab="messages">Messages ('+safeMessages.length+')</button><button type="button" data-tab="security">Password &amp; Security</button></nav><section class="vkt-account-section" data-panel="orders"><h3>Recent Orders</h3><div class="vkt-order-date-filter"><label>From date<input type="date" id="vkt-orders-from-date"></label><label>To date<input type="date" id="vkt-orders-to-date"></label><button type="button" id="vkt-orders-clear-dates">Clear dates</button></div><p class="vkt-order-filter-summary" id="vkt-orders-filter-summary" aria-live="polite"></p><div class="vkt-order-list">'+orderRows+'</div>'+orderPagination+'</section><section class="vkt-account-section" data-panel="addresses" hidden><h3>Saved Addresses</h3><div id="vkt-address-list"></div><button type="button" class="btn" id="vkt-add-address">Add new address</button><form id="vkt-address-form" hidden><h4 id="vkt-address-form-title">Add address</h4><div class="vkt-address-grid"><label class="vkt-field"><input name="full_name" placeholder=" " required maxlength="180" autocomplete="name"><span>Full name</span></label><label class="vkt-field"><input name="phone" placeholder=" " required maxlength="30" type="tel" autocomplete="tel"><span>Mobile number</span></label><label class="vkt-field vkt-address-wide"><input name="address_line1" placeholder=" " required maxlength="250" autocomplete="address-line1"><span>Address line 1</span></label><label class="vkt-field vkt-address-wide"><input name="address_line2" placeholder=" " maxlength="250" autocomplete="address-line2"><span>Address line 2 (optional)</span></label><label class="vkt-field"><input name="city" placeholder=" " required maxlength="100" autocomplete="address-level2"><span>City</span></label><label class="vkt-field"><input name="state" placeholder=" " required maxlength="100" autocomplete="address-level1"><span>State</span></label><label class="vkt-field"><input name="postal_code" placeholder=" " required maxlength="20" autocomplete="postal-code"><span>Postal code</span></label><label class="vkt-field"><input name="country" placeholder=" " value="India" required maxlength="80" autocomplete="country-name"><span>Country</span></label></div><label class="vkt-default-address"><input type="checkbox" name="is_default"> <span>Set as my default delivery address</span></label><div class="vkt-address-actions"><button type="submit" class="btn">Save address</button><button type="button" class="btn" id="vkt-cancel-address">Cancel</button></div><p id="vkt-address-message" role="status"></p></form></section><section class="vkt-account-section" data-panel="wishlist" hidden><h3>My Wishlist</h3>'+wishlistRows+'</section><section class="vkt-account-section" data-panel="tryon" hidden><h3>Virtual Try-On History</h3><div class="vkt-tryon-history-list" id="vkt-tryon-history-list">'+tryonRows+'</div></section><section class="vkt-account-section" data-panel="profile" hidden><h3>Personal information</h3><form id="vkt-profile-form"><label>Full name<input name="full_name" required minlength="2" maxlength="180" value="'+esc(profile.full_name||'')+'"></label><label>Email address<input value="'+esc(profile.email||'')+'" disabled></label><small>Email address is used for sign-in and cannot be changed here.</small><label>Mobile number<input name="phone" type="tel" maxlength="30" value="'+esc(profile.phone||'')+'"></label><button type="submit" class="btn">Save profile</button><p id="vkt-profile-message" role="status"></p></form></section><section class="vkt-account-section" data-panel="payments" hidden><h3>Payment History</h3><div class="vkt-order-date-filter vkt-payment-date-filter"><label>From date<input type="date" id="vkt-payments-from-date"></label><label>To date<input type="date" id="vkt-payments-to-date"></label><button type="button" id="vkt-payments-clear-dates">Clear dates</button></div><p id="vkt-payments-filter-summary" class="vkt-order-filter-summary" aria-live="polite"></p><div id="vkt-payment-history-list">'+(safePayments.length?safePayments.map(p=>'<article class="vkt-account-card"><div><strong>Order '+esc(p.order_number||('#'+p.order_id))+'</strong><small>'+esc(p.gateway||'Payment')+' · '+esc(p.status||'pending')+' · '+esc(p.created_at?new Date(p.created_at).toLocaleString():'')+'</small></div><strong>'+money(p.amount||0)+'</strong></article>').join(''):'<p class="vkt-account-empty">No payment transactions are available yet.</p>')+'</div><div class="vkt-order-pagination vkt-payment-pagination"><button type="button" id="vkt-payments-prev" aria-label="Previous payments" disabled>‹</button><span id="vkt-payments-page-info" aria-live="polite">Page 1 of '+Math.max(1,Number(payments?.total_pages||1))+'</span><button type="button" id="vkt-payments-next" aria-label="Next payments" '+(Number(payments?.total_pages||1)>1?'':'disabled')+'>›</button></div></section><section class="vkt-account-section" data-panel="support" hidden><div class="vkt-support-heading"><div><span class="vkt-support-eyebrow">WE ARE HERE TO HELP</span><h3>Help &amp; Support</h3><p>Tell us what happened. Our VKT support team will review your request and follow up.</p></div><span class="vkt-support-icon" aria-hidden="true">✦</span></div><div class="vkt-support-layout"><form id="vkt-support-form"><div class="vkt-support-form-title"><strong>Raise a support request</strong><small>Share the details so we can assist you faster.</small></div><label class="vkt-field"><input name="subject" placeholder=" " required minlength="4" maxlength="160"><span>Subject</span></label><label class="vkt-field"><textarea name="message" placeholder=" " required minlength="10" maxlength="5000"></textarea><span>Describe your issue</span></label><div class="vkt-support-form-foot"><small>Please do not include passwords or full payment card details.</small><button type="submit" class="btn">Submit request <span aria-hidden="true">→</span></button></div><p id="vkt-support-message" role="status"></p></form><aside class="vkt-support-help"><strong>What happens next?</strong><ol><li>Your request is recorded securely.</li><li>Our team reviews the issue.</li><li>We contact you using your registered details.</li></ol><small>Keep your request number for future reference.</small></aside></div><div class="vkt-support-issues-heading"><h4>Your support requests</h4><span>Track issues you have raised</span></div>'+ (safeIssues.length?safeIssues.map(x=>'<article class="vkt-account-card"><div><strong>Support request #'+x.id+' · '+esc(x.details?.subject||'Issue')+'</strong><small>'+esc(x.details?.status||'Received')+' · '+esc(x.created_at?new Date(x.created_at).toLocaleString():'')+'</small></div></article>').join(''):'<p class="vkt-account-empty">You have not raised any support issues.</p>') +'</section><section class="vkt-account-section" data-panel="notifications" hidden><h3>Notifications</h3>'+ (safeNotifications.length?['product','order','issue'].map(category=>{const items=safeNotifications.filter(x=>classifyCustomerNotification(x)===category);if(!items.length)return '';const title=category==='product'?'Product notifications':category==='order'?'Order notifications':'Issue notifications';return '<h4 class="vkt-notification-category">'+title+'</h4>'+items.map(x=>'<article class="vkt-account-card"><div><strong>'+esc(String(x.type||title).replaceAll('_',' '))+'</strong><small>'+esc(x.details?.product_name||x.details?.subject||x.details?.order_number||'VKT '+category+' update')+' · '+esc(x.created_at?new Date(x.created_at).toLocaleString():'')+'</small></div></article>').join('');}).join(''):'<p class="vkt-account-empty">No product, order or issue notifications yet.</p>') +'</section><section class="vkt-account-section" data-panel="messages" hidden><h3>Messages from VKT</h3>'+ (safeMessages.length?safeMessages.map(x=>'<article class="vkt-account-card vkt-message-card"><div><strong>'+esc(x.subject||'VKT update')+'</strong><small>'+esc(x.category||'Message')+' · '+esc(x.status||'sent')+' · '+esc(x.created_at?new Date(x.created_at).toLocaleString():'')+'</small></div><button type="button" class="vkt-message-open" data-message-id="'+x.id+'">Read message</button><div class="vkt-message-inline" hidden></div></article>').join(''):'<p class="vkt-account-empty">No messages from the VKT team yet.</p>') +'<div id="vkt-message-reader"></div></section><section class="vkt-account-section" data-panel="security" hidden><h3>Password &amp; Security</h3><p>Reset your password using a secure email verification code.</p><button type="button" class="btn" id="vkt-start-password-reset">Reset password</button><p class="vkt-account-empty">Never share your password or verification code with anyone.</p></section><div class="vkt-account-footer"><button type="button" class="btn" id="vkt-account-logout">Sign Out</button><button type="button" class="btn" onclick="hideModal(\'account\')">Continue Shopping</button></div>';
  const accountClose=box.querySelector('button.x');
  if(accountClose){accountClose.type='button';accountClose.setAttribute('aria-label','Close account');accountClose.removeAttribute('onclick');accountClose.style.cssText+=';position:sticky;top:8px;z-index:10020;float:right;pointer-events:auto;touch-action:manipulation;cursor:pointer;';accountClose.addEventListener('click',event=>{event.preventDefault();event.stopPropagation();hideModal('account');});}
  const wishlistPanel=box.querySelector('[data-panel="wishlist"]');
  if(!document.getElementById('vkt-wishlist-account-style')){
   const style=document.createElement('style');style.id='vkt-wishlist-account-style';style.textContent='.vkt-wishlist-account-card{display:grid!important;grid-template-columns:132px minmax(0,1fr);align-items:center!important;gap:18px!important;padding:14px!important}.vkt-account-wishlist-image,.vkt-account-wishlist-placeholder{width:132px;height:148px;object-fit:cover;border-radius:10px;background:#f7eee3}.vkt-account-wishlist-placeholder{display:grid;place-content:center;text-align:center;color:#8e174b;font:700 14px Georgia,serif}.vkt-account-wishlist-info{min-width:0;display:grid;gap:8px}.vkt-account-wishlist-info>strong{font:600 17px Georgia,serif;color:#542039}.vkt-wishlist-variant-label,.vkt-wishlist-quantity-label{display:flex;align-items:center;gap:8px;flex-wrap:wrap;color:#65545b;font-size:13px}.vkt-wishlist-variant,.vkt-wishlist-quantity{min-width:100px;max-width:160px;padding:8px;border:1px solid #ddcfbb;border-radius:8px;background:#fffdf8;color:#45283a}.vkt-wishlist-actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:3px}.vkt-wishlist-actions button{border:1px solid #8e174b;border-radius:18px;padding:9px 14px;background:#fff;color:#8e174b;font-weight:700;cursor:pointer}.vkt-wishlist-actions .vkt-wishlist-buy{background:#8e174b;color:#fff}.vkt-wishlist-actions button:disabled{opacity:.55;cursor:wait}@media(max-width:600px){.vkt-wishlist-account-card{grid-template-columns:88px minmax(0,1fr);gap:11px!important;padding:10px!important}.vkt-account-wishlist-image,.vkt-account-wishlist-placeholder{width:88px;height:112px}.vkt-account-wishlist-info>strong{font-size:15px}.vkt-wishlist-actions button{padding:8px 10px;font-size:12px}}';
   document.head.append(style);
  }
  const renderAccountWishlist=()=>{
   const navButton=box.querySelector('[data-tab="wishlist"]');
   if(navButton)navButton.textContent='Wishlist ('+safeWishlist.length+')';
   wishlistPanel.innerHTML='<h3>My Wishlist</h3>'+(safeWishlist.length?safeWishlist.map(w=>{
    const productId=Number(w.product_id||w.id||0),product=products.find(p=>Number(p.id)===productId)||w.product||{},image=w.image_url||w.image_path||w.image||w.primary_image||product.image_url||product.image_path||product.image||product.primary_image||'',variants=Array.isArray(product.variants)?product.variants:(Array.isArray(w.variants)?w.variants:[]),stock=product.stock_quantity??w.stock_quantity;
    const options=variants.length?'<label class="vkt-wishlist-variant-label">Choose size / variant<select class="vkt-wishlist-variant"><option value="">Select option</option>'+variants.map(v=>'<option value="'+Number(v.id)+'">'+esc(v.name||v.label||v.size||v.color||('Option '+v.id))+'</option>').join('')+'</select></label>':'';
    return '<article class="vkt-account-card vkt-wishlist-account-card" data-wishlist-product="'+productId+'">'+(image?'<img class="vkt-account-wishlist-image" src="'+esc(image)+'" alt="'+esc(w.name||product.name||'VKT product')+'" loading="lazy">':'<div class="vkt-account-wishlist-placeholder">VKT<br>Collection</div>')+'<div class="vkt-account-wishlist-info"><strong>'+esc(w.name||product.name||'Saved product')+'</strong><small>'+money(w.price||product.retail_price||product.price||0)+'</small>'+options+'<label class="vkt-wishlist-quantity-label">Quantity<input class="vkt-wishlist-quantity" type="number" min="1" max="'+(stock!=null?Math.max(1,Number(stock)):999)+'" value="1"></label><div class="vkt-wishlist-actions"><button type="button" class="vkt-wishlist-move" data-product-id="'+productId+'">Move to Cart</button><button type="button" class="vkt-wishlist-buy" data-product-id="'+productId+'">Buy Now</button><button type="button" class="vkt-wishlist-edit" data-product-id="'+productId+'">Remove</button></div></div></article>';
   }).join(''):'<p class="vkt-account-empty">Your wishlist is empty. It syncs to your account on every device when you sign in.</p>');
   wishlistPanel.querySelectorAll('.vkt-wishlist-move,.vkt-wishlist-buy').forEach(button=>button.addEventListener('click',async()=>{
    const id=Number(button.dataset.productId),item=safeWishlist.find(w=>Number(w.product_id||w.id)===id),product=products.find(p=>Number(p.id)===id)||item?.product||item;
    if(!item||!product){note('Product details are unavailable. Please refresh the wishlist.');return;}
    const card=button.closest('.vkt-wishlist-account-card'),variantSelect=card.querySelector('.vkt-wishlist-variant'),quantityInput=card.querySelector('.vkt-wishlist-quantity'),variantId=variantSelect?.value?Number(variantSelect.value):null,quantity=Math.max(1,Number(quantityInput?.value||1)),variants=Array.isArray(product.variants)?product.variants:(Array.isArray(item.variants)?item.variants:[]);
    if(variants.length&&!variantId){note('Please select a size or variant first.');variantSelect?.focus();return;}
    const stock=Number(product.stock_quantity??item.stock_quantity??999);if(quantity>stock){note('Requested quantity is greater than available stock.');quantityInput?.focus();return;}
    if(button.classList.contains('vkt-wishlist-buy')&&!confirmStoreAction('Buy '+(item.name||product.name||'this product')+' now and proceed to your cart?'))return;
    if(button.classList.contains('vkt-wishlist-move')&&!confirmStoreAction('Move '+(item.name||product.name||'this product')+' to your cart?'))return;
    button.disabled=true;
    const added=await add({id,name:item.name||product.name},variantId,button,quantity,'retail');
    if(!added){button.disabled=false;return;}
    if(button.classList.contains('vkt-wishlist-move')){
     try{await api('/wishlist/'+id,{method:'DELETE'});const index=safeWishlist.findIndex(w=>Number(w.product_id||w.id)===id);if(index>=0)safeWishlist.splice(index,1);renderAccountWishlist();}
     catch(error){note('Added to cart, but could not remove it from wishlist: '+(error.message||'Please try again.'));}
    }
    showCart();
   }));
   wishlistPanel.querySelectorAll('.vkt-wishlist-edit').forEach(button=>button.addEventListener('click',async()=>{
    const id=Number(button.dataset.productId);if(!confirmStoreAction('Remove this product from your wishlist?'))return;button.disabled=true;
    try{await api('/wishlist/'+id,{method:'DELETE'});const index=safeWishlist.findIndex(w=>Number(w.product_id||w.id)===id);if(index>=0)safeWishlist.splice(index,1);renderAccountWishlist();}
    catch(error){note(error.message||'Unable to update your wishlist.');button.disabled=false;}
   }));
  };
  renderAccountWishlist();
  box.querySelectorAll('.vkt-tryon-delete').forEach(button=>button.addEventListener('click',async()=>{
   if(!confirm('Permanently delete the uploaded photo and generated result for this try-on?'))return;
   button.disabled=true;
   try{await api('/virtual-tryon/jobs/'+encodeURIComponent(button.dataset.jobId),{method:'DELETE'});button.closest('.vkt-tryon-history-card')?.remove();note('Virtual Try-On history and images deleted.');}
   catch(error){note(error.message||'Unable to delete this Try-On history item.');button.disabled=false;}
  }));
  box.querySelectorAll('.vkt-tryon-history-list img[data-tryon-src]').forEach(async image=>{
   try{
    const response=await fetch(image.dataset.tryonSrc,{headers:{Authorization:'Bearer '+token}});
    if(!response.ok)throw new Error('Image unavailable');
    const url=URL.createObjectURL(await response.blob());image.src=url;
    image.addEventListener('load',()=>URL.revokeObjectURL(url),{once:true});
   }catch(_){image.replaceWith(Object.assign(document.createElement('span'),{textContent:'Image unavailable'}));}
  });
  const ordersPanel=box.querySelector('[data-panel="orders"]');
  const updateOrdersPage=()=>{const total=filteredOrders().length,totalPages=Math.max(1,Math.ceil(total/ordersPageSize));ordersPage=Math.min(ordersPage,totalPages-1);ordersPanel.querySelector('.vkt-order-list').innerHTML=renderOrderRows();const info=ordersPanel.querySelector('.vkt-order-page-info');if(info)info.textContent='Page '+(ordersPage+1)+' of '+totalPages+' · '+total+' orders';const previous=ordersPanel.querySelector('.vkt-order-page-prev'),next=ordersPanel.querySelector('.vkt-order-page-next'),pager=ordersPanel.querySelector('.vkt-order-pagination');if(previous)previous.disabled=ordersPage===0;if(next)next.disabled=ordersPage>=totalPages-1;if(pager)pager.hidden=total<=ordersPageSize;const summary=ordersPanel.querySelector('#vkt-orders-filter-summary');if(summary)summary.textContent=ordersFromDate||ordersToDate?'Showing '+total+' order(s) for the selected date range.':'Showing your latest orders.';};
  const fromDateInput=ordersPanel?.querySelector("#vkt-orders-from-date"),toDateInput=ordersPanel?.querySelector("#vkt-orders-to-date");
  const applyOrderDateFilter=()=>{ordersFromDate=fromDateInput?.value||"";ordersToDate=toDateInput?.value||"";if(ordersFromDate&&ordersToDate&&ordersFromDate>ordersToDate){toDateInput.setCustomValidity("To date must be on or after the From date.");toDateInput.reportValidity();return;}toDateInput?.setCustomValidity("");ordersPage=0;updateOrdersPage();};
  fromDateInput?.addEventListener("change",applyOrderDateFilter);toDateInput?.addEventListener("change",applyOrderDateFilter);
  ordersPanel?.querySelector("#vkt-orders-clear-dates")?.addEventListener("click",()=>{if(fromDateInput)fromDateInput.value="";if(toDateInput)toDateInput.value="";ordersFromDate="";ordersToDate="";ordersPage=0;updateOrdersPage();});
  ordersPanel?.addEventListener('click',event=>{const detail=event.target.closest('.vkt-order-details');if(detail){showCustomerOrder(Number(detail.dataset.orderId),box);return;}if(event.target.closest('.vkt-order-page-prev')){ordersPage=Math.max(0,ordersPage-1);updateOrdersPage();}else if(event.target.closest('.vkt-order-page-next')){ordersPage=Math.min(Math.ceil(safeOrders.length/ordersPageSize)-1,ordersPage+1);updateOrdersPage();}});
  const accountNav=box.querySelector('.vkt-account-nav');
  if(accountNav&&!box.querySelector('.vkt-account-menu-toggle')){
   const menuToggle=document.createElement('button');
   menuToggle.type='button';menuToggle.className='vkt-account-menu-toggle';
   menuToggle.setAttribute('aria-expanded','false');
   menuToggle.innerHTML='<span class="vkt-burger-mark"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M4 6h16M4 12h16M4 18h16"/></svg><span>Account Menu</span></span><span class="vkt-account-menu-chevron" aria-hidden="true">▾</span>';
   accountNav.parentNode.insertBefore(menuToggle,accountNav);
   const accountFooter=box.querySelector('.vkt-account-footer');
   const logoutButton=accountFooter?.querySelector('#vkt-account-logout');
   if(logoutButton){
    logoutButton.classList.add('vkt-account-menu-logout');
    logoutButton.innerHTML='Sign Out';
    accountNav.appendChild(logoutButton);
   }
   accountFooter?.remove();
   menuToggle.addEventListener('click',()=>{
    const opened=accountNav.classList.toggle('vkt-menu-open');
    menuToggle.setAttribute('aria-expanded',String(opened));
    menuToggle.querySelector('.vkt-account-menu-chevron').textContent=opened?'▴':'▾';
   });
  }
  let paymentPage=Number(payments?.page||1),paymentTotalPages=Number(payments?.total_pages||1),paymentFromDate="",paymentToDate="",paymentBusy=false;
  const paymentList=box.querySelector('#vkt-payment-history-list'),paymentInfo=box.querySelector('#vkt-payments-page-info'),paymentPrev=box.querySelector('#vkt-payments-prev'),paymentNext=box.querySelector('#vkt-payments-next'),paymentSummary=box.querySelector('#vkt-payments-filter-summary');
  const renderPayments=items=>{paymentList.innerHTML=items.length?items.map(p=>'<article class="vkt-account-card"><div><strong>Order '+esc(p.order_number||('#'+p.order_id))+'</strong><small>'+esc(p.gateway||'Payment')+' · '+esc(p.status||'pending')+' · '+esc(p.created_at?new Date(p.created_at).toLocaleString():'')+'</small></div><strong>'+money(p.amount||0)+'</strong></article>').join(''):'<p class="vkt-account-empty">No payment transactions match the selected dates.</p>';};
  const loadPaymentPage=async(nextPage=1)=>{if(paymentBusy)return;if(paymentFromDate&&paymentToDate&&paymentFromDate>paymentToDate){paymentSummary.textContent='From date cannot be after To date.';return;}paymentBusy=true;paymentPrev.disabled=paymentNext.disabled=true;paymentSummary.textContent='Loading payment history…';try{const q=new URLSearchParams({page:String(nextPage),limit:'10'});if(paymentFromDate)q.set('from_date',paymentFromDate);if(paymentToDate)q.set('to_date',paymentToDate);const result=await api('/account/payments/page?'+q.toString());paymentPage=Number(result.page||1);paymentTotalPages=Number(result.total_pages||1);renderPayments(Array.isArray(result.items)?result.items:[]);paymentInfo.textContent='Page '+paymentPage+' of '+paymentTotalPages;paymentPrev.disabled=paymentPage<=1;paymentNext.disabled=paymentPage>=paymentTotalPages;paymentSummary.textContent=(result.total||0)+' payment record(s)';}catch(error){paymentSummary.textContent=error.message||'Unable to load payment history.';paymentList.innerHTML='<p class="vkt-account-empty">Payment history could not be loaded.</p>';}finally{paymentBusy=false;}};
  box.querySelector('#vkt-payments-from-date')?.addEventListener('change',event=>{paymentFromDate=event.target.value;loadPaymentPage(1);});
  box.querySelector('#vkt-payments-to-date')?.addEventListener('change',event=>{paymentToDate=event.target.value;loadPaymentPage(1);});
  box.querySelector('#vkt-payments-clear-dates')?.addEventListener('click',()=>{paymentFromDate='';paymentToDate='';box.querySelector('#vkt-payments-from-date').value='';box.querySelector('#vkt-payments-to-date').value='';loadPaymentPage(1);});
  paymentPrev?.addEventListener('click',()=>loadPaymentPage(Math.max(1,paymentPage-1)));
  paymentNext?.addEventListener('click',()=>loadPaymentPage(Math.min(paymentTotalPages,paymentPage+1)));
  box.querySelectorAll('[data-tab]').forEach(btn=>btn.addEventListener('click',()=>{
   box.querySelectorAll('[data-tab]').forEach(x=>x.classList.toggle('active',x===btn));
   box.querySelectorAll('[data-panel]').forEach(x=>x.hidden=x.dataset.panel!==btn.dataset.tab);
   if(window.matchMedia('(max-width:700px)').matches&&accountNav){
    accountNav.classList.remove('vkt-menu-open');
    const toggle=box.querySelector('.vkt-account-menu-toggle');
    if(toggle){toggle.setAttribute('aria-expanded','false');toggle.querySelector('.vkt-account-menu-chevron').textContent='▾';}
   }
  }));
  const addressList=box.querySelector('#vkt-address-list'),addressForm=box.querySelector('#vkt-address-form');let editingAddressId=null;
  function renderAddresses(){
   addressList.innerHTML=safeAddresses.length?safeAddresses.map(a=>'<article class="vkt-account-card"><div><strong>'+esc(a.full_name||'')+(a.is_default?' · Default':'')+'</strong><small>'+esc([a.phone,a.address_line1,a.address_line2,a.city,a.state,a.postal_code,a.country].filter(Boolean).join(', '))+'</small></div><div><button type="button" class="vkt-address-edit" data-id="'+a.id+'">Edit</button><button type="button" class="vkt-address-delete" data-id="'+a.id+'">Delete</button></div></article>').join(''):'<p class="vkt-account-empty">No saved delivery addresses.</p>';
   addressList.querySelectorAll('.vkt-address-edit').forEach(btn=>btn.onclick=()=>{const a=safeAddresses.find(x=>x.id===Number(btn.dataset.id));if(!a)return;editingAddressId=a.id;Object.entries(a).forEach(([k,v])=>{const input=addressForm.elements[k];if(input){if(input.type==='checkbox')input.checked=!!v;else input.value=v??'';}});box.querySelector('#vkt-address-form-title').textContent='Edit address';addressForm.hidden=false;});
   addressList.querySelectorAll('.vkt-address-delete').forEach(btn=>btn.onclick=async()=>{if(!confirm('Delete this saved address?'))return;try{await api('/account/addresses/'+btn.dataset.id,{method:'DELETE'});safeAddresses.splice(safeAddresses.findIndex(x=>x.id===Number(btn.dataset.id)),1);renderAddresses();}catch(e){note(e.message);}});
  }
  renderAddresses();
  box.querySelector('#vkt-add-address').onclick=()=>{editingAddressId=null;addressForm.reset();addressForm.elements.country.value='India';box.querySelector('#vkt-address-form-title').textContent='Add address';addressForm.hidden=false;};
  box.querySelector('#vkt-cancel-address').onclick=()=>{addressForm.hidden=true;};
  addressForm.onsubmit=async ev=>{ev.preventDefault();const payload=Object.fromEntries(new FormData(addressForm).entries());payload.is_default=addressForm.elements.is_default.checked;try{const saved=await api('/account/addresses'+(editingAddressId?'/'+editingAddressId:''),{method:editingAddressId?'PUT':'POST',body:JSON.stringify(payload)});if(saved.is_default)safeAddresses.forEach(x=>x.is_default=false);const i=safeAddresses.findIndex(x=>x.id===saved.id);if(i>=0)safeAddresses[i]=saved;else safeAddresses.unshift(saved);addressForm.hidden=true;renderAddresses();note('Address saved.');}catch(e){box.querySelector('#vkt-address-message').textContent=e.message;}};
  box.querySelector('#vkt-profile-form').onsubmit=async ev=>{ev.preventDefault();const form=ev.currentTarget;try{const saved=await api('/account/profile',{method:'PUT',body:JSON.stringify({full_name:form.elements.full_name.value,phone:form.elements.phone.value})});box.querySelector('#vkt-profile-message').textContent='Profile updated successfully.';box.querySelector('.vkt-account-head h2').textContent=saved.full_name;}catch(e){box.querySelector('#vkt-profile-message').textContent=e.message;}};
  box.querySelectorAll('.vkt-message-open').forEach(button=>button.addEventListener('click',async()=>{
   const card=button.closest('.vkt-message-card'),reader=card?.querySelector('.vkt-message-inline');
   if(!reader)return;
   const isOpen=!reader.hidden;
   box.querySelectorAll('.vkt-message-inline').forEach(x=>{x.hidden=true;x.innerHTML='';});
   box.querySelectorAll('.vkt-message-open').forEach(x=>{x.textContent='Read message';x.setAttribute('aria-label','Read message');x.classList.remove('vkt-message-back');});
   if(isOpen)return;
   reader.hidden=false;reader.innerHTML='<p class="vkt-account-empty">Opening message…</p>';button.textContent='←';button.setAttribute('aria-label','Back to messages collection');button.classList.add('vkt-message-back');
   try{const message=await api('/account/messages/'+button.dataset.messageId);reader.innerHTML='<div class="vkt-message-content"><h4>'+esc(message.subject||'VKT message')+'</h4><small>'+esc(message.sent_at?new Date(message.sent_at).toLocaleString():'')+'</small><p style="white-space:pre-wrap;line-height:1.7">'+esc(String(message.body||'').replace(/\\r\\n|\\n|\\r/g,'\n').replace(/\r\n?/g,'\n'))+'</p></div>';}
   catch(error){reader.textContent=error.message||'Unable to open this message.';}
  }));
  box.querySelector('#vkt-support-form')?.addEventListener('submit',async ev=>{ev.preventDefault();const form=ev.currentTarget;const button=form.querySelector('button[type=submit]');button.disabled=true;button.textContent='Submitting…';try{const result=await api('/account/issues',{method:'POST',body:JSON.stringify({subject:form.elements.subject.value,message:form.elements.message.value})});box.querySelector('#vkt-support-message').textContent='Your request #'+result.id+' has been sent to VKT Support.';form.reset();}catch(error){box.querySelector('#vkt-support-message').textContent=error.message||'Unable to submit your request.';}finally{button.disabled=false;button.textContent='Submit support request';}});
  box.querySelector('#vkt-start-password-reset')?.addEventListener('click',()=>{hideModal('account');login();$('#vkt-auth-links [data-auth-action="forgot"]')?.click();const emailInput=$('#vkt-auth')?.elements?.email;if(emailInput)emailInput.value=profile.email||user?.email||'';});
  $('#vkt-account-logout')?.addEventListener('click',()=>{
  token='';
  localStorage.removeItem('vkt_access_token');
  setCustomerCatalogueMode(false);
  updateStorefrontAccountButton(null);
  hideModal('account');
  window.location.replace('https://vktsilksandsarees.in/');
 });
  note('Signed in successfully.');
 }catch(e){
  box.innerHTML='<button class="x" onclick="hideModal(\'account\')">×</button><h2>Welcome back</h2><p>Signed in, but account details could not be loaded.</p><p>'+esc(e.message||'Please try again.')+'</p><button class="btn" id="vkt-account-retry">Retry</button><button class="btn" onclick="hideModal(\'account\')">Continue Shopping</button>';
  $('#vkt-account-retry').onclick=()=>showCustomerDashboard(user);
 }
}
async function openAccount(){
 if(!token){login();return;}
 try{
  const user=await api('/auth/me');
  if(user.role==='customer'){installVktIdleGuard();await showCustomerDashboard(user);return;}
  const box=$('#account .modal');if(!box)return;
  showModal('account');
  box.innerHTML='<button class="x" onclick="hideModal(\'account\')">×</button><h2>Staff / Admin account</h2><p>This account belongs to the VKT team. Use the dedicated portal for administration.</p><a class="btn" href="/admin/">Open Staff &amp; Admin Portal</a><button type="button" class="btn" id="vkt-storefront-signout">Sign out</button>';
  box.querySelector('#vkt-storefront-signout')?.addEventListener('click',()=>{token='';localStorage.removeItem('vkt_access_token');try{sessionStorage.removeItem('vkt_admin_handoff_token');}catch(_){}setCustomerCatalogueMode(false);updateStorefrontAccountButton(null);hideModal('account');window.location.replace('https://vktsilksandsarees.in/');});
 }catch(error){
  if(error?.status===401||error?.status===403){
   token='';localStorage.removeItem('vkt_access_token');updateStorefrontAccountButton(null);login();return;
  }
  // Network/server errors must not discard a valid customer session or force another login.
  const box=$('#account .modal');
  if(box){
   showModal('account');
   box.innerHTML='<button class="x" id="vkt-session-error-close" type="button" aria-label="Close">×</button><h2>Your session is still active</h2><p>We could not load your dashboard right now. Please retry without signing in again.</p><p role="status">'+esc(error?.message||'Temporary connection issue.')+'</p><button class="btn" id="vkt-account-retry">Retry dashboard</button><button class="btn" id="vkt-account-continue">Continue shopping</button>';
   box.querySelector('#vkt-session-error-close')?.addEventListener('click',()=>hideModal('account'));
   box.querySelector('#vkt-account-retry')?.addEventListener('click',()=>openAccount());
   box.querySelector('#vkt-account-continue')?.addEventListener('click',()=>{hideModal('account');setCustomerCatalogueMode(true);$('#shop')?.scrollIntoView({behavior:'smooth',block:'start'});});
  }else note(error?.message||'Unable to load your dashboard. Your session is retained.');
 }
}
async function openWishlist(){
 if(!token){login();return;}
 try{
  const user=await api('/auth/me');
  if(user.role!=='customer'){await openAccount();return;}
  const overlay=$('#account'),box=$('#account .modal');
  if(!box)throw new Error('Wishlist is unavailable.');
  overlay?.classList.add('vkt-page-overlay');
  showModal('account');
  box.innerHTML='<button type="button" class="x" id="vkt-wishlist-close" aria-label="Close wishlist">×</button><div class="vkt-modal-brand"><img src="/assets/images/vkt-brand-logo.webp" alt="VKT Silks &amp; Sarees"><strong>VKT Silks &amp; Sarees</strong></div><header class="vkt-fullpage-heading"><span>YOUR PERSONAL COLLECTION</span><h1>My Wishlist</h1><p>Products you have saved for later.</p></header><div id="vkt-wishlist-content" class="vkt-wishlist-grid"><p class="vkt-account-empty">Loading your wishlist…</p></div><footer class="vkt-fullpage-footer"><button type="button" class="btn" id="vkt-wishlist-profile">My Profile</button><button type="button" class="btn" id="vkt-wishlist-shop">Continue Shopping</button></footer>';
  $('#vkt-wishlist-close')?.addEventListener('click',()=>hideModal('account'));
  $('#vkt-wishlist-profile')?.addEventListener('click',()=>showCustomerDashboard(user));
  $('#vkt-wishlist-shop')?.addEventListener('click',()=>hideModal('account'));
  const items=await api('/wishlist'),rows=Array.isArray(items)?items:[];updateWishlistBadge(rows.length);
  const content=$('#vkt-wishlist-content');
  const renderWishlist=()=>{
   content.innerHTML=rows.length?rows.map(item=>{
    const image=item.image_url||item.image_path||item.image||item.primary_image||'';
    return '<article class="vkt-wishlist-product">'+(image?'<img src="'+esc(image)+'" alt="'+esc(item.name||'Saved product')+'" loading="lazy">':'<div class="vkt-wishlist-placeholder">VKT Collection</div>')+'<div class="vkt-wishlist-product-copy"><span>VKT COLLECTION</span><h3>'+esc(item.name||'Saved product')+'</h3><strong>'+money(item.price||0)+'</strong><button type="button" class="vkt-wishlist-remove" data-product-id="'+Number(item.product_id||0)+'">Remove from wishlist</button></div></article>';
   }).join(''):'<div class="vkt-wishlist-empty"><span>♡</span><h2>Your wishlist is waiting</h2><p>Save products you love and they will appear here.</p><button type="button" class="btn" id="vkt-wishlist-empty-shop">Explore Collection</button></div>';
   content.querySelectorAll('.vkt-wishlist-remove').forEach(button=>button.addEventListener('click',async()=>{
    const id=Number(button.dataset.productId);button.disabled=true;
    try{await api('/wishlist/'+id,{method:'DELETE'});const index=rows.findIndex(item=>Number(item.product_id)===id);if(index>=0)rows.splice(index,1);updateWishlistBadge(rows.length);renderWishlist();}
    catch(error){note(error.message||'Unable to remove this product.');button.disabled=false;}
   }));
   $('#vkt-wishlist-empty-shop')?.addEventListener('click',()=>hideModal('account'));
  };
  renderWishlist();
 }catch(error){
  const content=$('#vkt-wishlist-content');if(content)content.innerHTML='<p class="vkt-account-empty">'+esc(error.message||'Unable to load your wishlist.')+'</p>';
 }
}

function ensureLogin(){if(isVktKioskSession&&token)return true;if(syncStorefrontToken())return true;login();return false;}
// Handle the header account action at window capture, before page-level
// handlers can swallow the click. The same path works on #shop and #contact.
if(!window.__vktGuestAuthClickGuard){
 window.__vktGuestAuthClickGuard=true;
 window.addEventListener('click',event=>{
  const target=event.target instanceof Element?event.target:null;
  if(!target)return;
  const signIn=target.closest('.head .signin-tool,.nav-signin-tool,.tools .signin-tool');
  const avatar=target.closest('.head .customer-avatar-tool');
  const signOut=target.closest('.head .signout-tool');
  const protectedAction=target.closest('.vkt-add,.vkt-buy-now,.vkt-wish');
  if(!signIn&&!avatar&&!signOut&&!protectedAction)return;
  if(signOut){
   event.preventDefault();event.stopPropagation();event.stopImmediatePropagation();
   if(syncStorefrontToken())performStorefrontSignOut();
   return;
  }
  if(protectedAction){
   event.preventDefault();event.stopPropagation();event.stopImmediatePropagation();
   const action=protectedAction.classList.contains('vkt-buy-now')?'buy':protectedAction.classList.contains('vkt-wish')?'wishlist':'cart';
   handleProtectedProductAction(protectedAction,action).catch(error=>{console.error('[VKT] Product action failed:',error);note(error.message||'Unable to complete this action. Please try again.');});
   return;
  }
  event.preventDefault();event.stopPropagation();event.stopImmediatePropagation();
  const profileMenu=document.getElementById('vkt-profile-menu');
  if(profileMenu)profileMenu.hidden=true;
  if(avatar){
   if(!syncStorefrontToken()){login();return;}
   // Avatar opens the full customer account dashboard directly, not a small dropdown.
   openAccount().catch(error=>note(error.message||'Unable to open your account.'));
   return;
  }
  if(signIn){login();return;}
 },true);
}

function requestGuestProductAction(product,action,options={}){if(syncStorefrontToken())return false;pendingGuestProductAction={productId:Number(product.id),action,variantId:options.variantId||null,quantity:Math.max(1,Number(options.quantity||1)),pricingMode:options.pricingMode||'retail'};const viewer=document.getElementById('vkt-product-viewer');if(viewer)viewer.style.display='none';login();return true;}
function openProductReview(product){
 if(!product)return;
 hideModal('account');
 showProductDetails(product);
 const viewer=document.getElementById('vkt-product-viewer');
 const focusReview=(attempt=0)=>{
  const form=viewer?.querySelector('#vkt-review-form');
  const section=viewer?.querySelector('#vkt-product-reviews');
  if(form&&section){section.scrollIntoView({behavior:'smooth',block:'start'});form.querySelector('[name="rating"]')?.focus({preventScroll:true});return;}
  if(attempt<24)setTimeout(()=>focusReview(attempt+1),250);
 };
 focusReview();
}
async function completeGuestProductAction(){const intent=pendingGuestProductAction;pendingGuestProductAction=null;if(!intent)return;const product=products.find(item=>Number(item.id)===intent.productId);if(!product){note('The selected product is no longer available. Please select it again.');return;}if(intent.action==='cart'){await add(product,intent.variantId,null,intent.quantity,intent.pricingMode);return;}if(intent.action==='buy'){if(await add(product,intent.variantId,null,intent.quantity,intent.pricingMode))showCart();return;}if(intent.action==='wishlist'){await wish(product,null);return;}if(intent.action==='tryon')tryOn(product,intent.variantId);if(intent.action==='review')openProductReview(product);}
function handleReviewDeepLink(){
 if(reviewDeepLinkHandled)return;
 const id=new URLSearchParams(location.search).get('review_product');
 if(!id)return;
 const product=products.find(item=>String(item.id)===String(id));
 if(!product)return;
 reviewDeepLinkHandled=true;
 if(!syncStorefrontToken()){pendingGuestProductAction={productId:Number(product.id),action:'review'};login();return;}
 openProductReview(product);
}
async function handleProtectedProductAction(button,action){
 const viewer=button.closest('#vkt-product-viewer');
 const card=button.closest('.product[data-id]');
 const productId=viewer?.dataset.productId||card?.dataset.id;
 const product=products.find(item=>String(item.id)===String(productId));
 if(!product){note('Product details could not be loaded. Please refresh the collection and try again.');return;}
 const pricingMode=viewer?.querySelector('#vkt-detail-pricing-mode')?.value||card?.querySelector('.vkt-pricing-mode')?.value||'retail';
 const quantity=Math.max(1,Number(viewer?.querySelector('#vkt-detail-quantity')?.value||card?.querySelector('.vkt-order-quantity')?.value||1));
 const variantSelect=viewer?.querySelector('#vkt-detail-variant');
 const variantId=variantSelect?.value?Number(variantSelect.value):null;
 if(action!=='wishlist'&&(product.variants||[]).length&&!variantId){
  if(!viewer)showProductDetails(product);
  note('Please select the required size and colour options before continuing.');
  document.querySelector('#vkt-product-viewer .vkt-colour-size-picker')?.scrollIntoView({behavior:'smooth',block:'center'});
  return;
 }
 if(!syncStorefrontToken()){
  pendingGuestProductAction={productId:Number(product.id),action,variantId,quantity,pricingMode};
  if(viewer)viewer.style.display='none';
  login();
  return;
 }
 if(action!=='wishlist'){
  const minimum=pricingMode==='wholesale'?Number(product.wholesale_min_order_qty||1):Number(product.retail_min_order_qty||1);
  if(quantity<minimum){note('Minimum '+(pricingMode==='wholesale'?'bulk':'retail')+' order quantity is '+minimum+'.');return;}
 }
 if(action==='wishlist'){await wish(product,button);return;}
 if(await add(product,variantId,button,quantity,pricingMode)){if(action==='buy'){if(viewer)viewer.style.display='none';showCart();}}
}
if(isVktKioskSession){
 let kioskAuthReceived=false;
 const announceKioskReady=()=>{
  if(kioskAuthReceived||!window.opener)return;
  window.opener.postMessage({type:'VKT_KIOSK_AUTH_READY'},location.origin);
 };
 window.addEventListener('message',event=>{
  if(event.origin!==location.origin||event.source!==window.opener||event.data?.type!=='VKT_ADMIN_KIOSK_AUTH'||typeof event.data.token!=='string'||!event.data.token.trim())return;
  kioskAuthReceived=true;token=event.data.token;
  try{sessionStorage.setItem('vkt_admin_handoff_token',token);}catch(_){}
  tryOn(null);
 });
 announceKioskReady();
 const kioskReadyTimer=setInterval(()=>{
  if(kioskAuthReceived||!window.opener){clearInterval(kioskReadyTimer);return;}
  announceKioskReady();
 },500);
 setTimeout(()=>clearInterval(kioskReadyTimer),15000);
}
async function add(p,variantId,button,quantity=1,pricingMode='retail',selectedColour='',selectedVariantLabel=''){
 if(!ensureLogin())return false;
 // Variant selection is validated by the product-detail controls before this call.
 // Colour-only products legitimately have no ProductVariant ID, so do not reject them here.
 setBusy(button,true,'Adding…');
 try{
  // Keep the same customer token for the write and read-back. A successful
  // POST alone is not enough to tell the customer the item is ready for checkout.
  const sessionToken=syncStorefrontToken();
  const payload={product_id:Number(p.id),...(variantId?{variant_id:Number(variantId)}:{}),...(selectedColour?{selected_colour:String(selectedColour)}:{}),...(selectedVariantLabel?{selected_variant_label:String(selectedVariantLabel)}:{}),quantity:Number(quantity),pricing_mode:pricingMode};
  const added=await api('/cart/items',{method:'POST',body:JSON.stringify(payload)});
  const cart=await api('/cart');
  const rows=Array.isArray(cart.items)?cart.items:[];
  const persisted=rows.find(item=>Number(item.product_id)===Number(p.id)&&
   (variantId?Number(item.variant_id)===Number(variantId):!item.variant_id)&&
   String(item.selected_colour||'').trim().toLowerCase()===String(selectedColour||'').trim().toLowerCase());
  if(!persisted||Number(persisted.quantity)<Number(added.quantity||quantity)){
   throw new Error('The product was accepted but could not be confirmed in your cart. Please open your cart and try again.');
  }
  updateCartBadge(rows.reduce((sum,item)=>sum+Number(item.quantity||0),0));
  showActionToast('Added to cart');
  return true;
 }catch(e){
  console.error('[VKT] Add-to-cart failed or could not be verified:',{productId:p?.id,variantId,quantity,pricingMode,status:e?.status,message:e?.message});
  note(e.message||'Unable to add this product to your cart. Please try again.');
  return false;
 }finally{setBusy(button,false);}
}
async function wish(p,button){if(!ensureLogin())return;setBusy(button,true,'Saving…');try{await api('/wishlist',{method:'POST',body:JSON.stringify({product_id:p.id})});await refreshWishlistBadge();showActionToast('Added to wishlist');}catch(e){note(e.message);}finally{setBusy(button,false);}}
function tryOn(product, preferredVariantId=null){
 if(!ensureLogin())return;
 const kioskMode=!product;
 let selectedProduct=product||null,selectedVariantId=preferredVariantId||null;
 const overlay=document.createElement('div');overlay.id='vkt-kiosk-mode';overlay.className='vkt-kiosk-overlay';
 const escAttr=value=>esc(String(value??''));
 overlay.innerHTML='<div class="vkt-kiosk-workspace" role="dialog" aria-modal="true" aria-labelledby="vkt-kiosk-title">'+
 '<header class="vkt-workspace-head"><div class="vkt-kiosk-brandline"><img src="/assets/images/vkt-brand-logo.webp" alt="VKT Silks &amp; Sarees"><strong>VKT Silks &amp; Sarees</strong><span class="vkt-kiosk-divider"></span><span class="vkt-kiosk-titleline">'+(kioskMode?'♧ Showroom Cloth Try-On':'♧ Virtual Try-On')+'</span></div>'+(kioskMode?'':'<button type="button" class="vkt-kiosk-dashboard" aria-label="Return to dashboard" title="Return to dashboard">⌂ Dashboard</button>')+'<button type="button" class="vkt-kiosk-close" aria-label="Close Virtual Try-On">×</button></header>'+
 '<div class="vkt-workspace-body"><aside id="vkt-product-drawer" class="vkt-product-drawer is-collapsed"><div class="vkt-drawer-heading"><div><strong>Explore collection</strong><small>Choose a product to try</small></div><button type="button" id="vkt-drawer-close" aria-label="Close product drawer">×</button></div><div class="vkt-category-list" id="vkt-category-list"><span class="vkt-drawer-loading">Loading categories…</span></div><div class="vkt-drawer-products" id="vkt-drawer-products"></div><div class="vkt-drawer-pick"><div id="vkt-picked-label" aria-live="polite">Select a product to try on</div><select id="vkt-picked-variant" aria-label="Choose size or colour" hidden></select></div></aside>'+
 '<main class="vkt-live-main"><div class="vkt-live-toolbar" id="vkt-live-toolbar"><button type="button" id="vkt-toggle-drawer">⌂ Change Product</button><div class="vkt-mode-switch"><button type="button" class="is-active" data-mode="catalogue">Virtual Try-On</button><button type="button" data-mode="cloth">My cloth</button></div><span id="vkt-camera-label">Front camera</span></div>'+
 '<div class="vkt-live-stage" id="vkt-live-stage"><video id="vkt-live-video" autoplay muted playsinline></video><img id="vkt-live-preview" alt="Captured photograph" hidden><div class="vkt-live-empty" id="vkt-live-empty"><span>✦</span><strong>'+(kioskMode?'Stand in front of the camera with your cloth':'Your camera preview will appear here')+'</strong><small>'+(kioskMode?'Hold the saree or garment in your hands, or drape it over your shoulder.':'Allow camera access to begin')+'</small></div></div>'+
 '<div class="vkt-capture-strip" id="vkt-capture-strip"><div class="vkt-capture-card"><div><strong>1. Your photo</strong><small id="vkt-person-state">Required · full-length photo</small></div><button type="button" id="vkt-capture-person" disabled>◎ Capture</button><label>Upload<input type="file" id="vkt-person-upload" accept="image/jpeg,image/png,image/webp" hidden></label></div><div class="vkt-capture-card vkt-garment-capture" id="vkt-garment-capture"><div><strong>2. Cloth photo</strong><small id="vkt-garment-state">Spread the cloth clearly in frame</small></div><button type="button" id="vkt-capture-garment" disabled>◎ Capture cloth</button><label>Upload<input type="file" id="vkt-garment-upload" accept="image/jpeg,image/png,image/webp" hidden></label></div></div>'+
 '<div class="vkt-live-actions" id="vkt-live-actions"><button type="button" id="vkt-generate" disabled>'+(kioskMode?'◎ Capture & Generate Try-On':'✦ Generate Try-On')+'</button> <button type="button" id="vkt-back-product">← Back to Product</button></div> <p class="vkt-kiosk-status" id="vkt-kiosk-status" role="status" aria-live="polite">Starting your camera…</p><p class="vkt-kiosk-credit">Virtual Try-on by Menmozhi Technologies Pvt Ltd</p><div class="vkt-workspace-foot"><span>Photos are private to your account and VKT Super Admin, and follow the configured retention policy.</span><button type="button" id="vkt-kiosk-history">My Try-On History</button></div></main></div></div>';
 document.body.append(overlay);


 const $id=id=>overlay.querySelector('#'+id);
 const video=$id('vkt-live-video'),preview=$id('vkt-live-preview'),empty=$id('vkt-live-empty'),status=$id('vkt-kiosk-status');
 // Explicitly size and layer the live video for customer mode as well as kiosk mode.
 // Without this, non-kiosk layouts can leave the video at the browser's default 300x150 size.
 const stage=$id('vkt-live-stage');
 stage.style.position='relative';stage.style.overflow='hidden';
 Object.assign(video.style,{position:'absolute',inset:'0',width:'100%',height:'100%',maxWidth:'100%',maxHeight:'100%',objectFit:'cover',display:'block',zIndex:'1',background:'#000'});
 if(kioskMode){video.style.transform='scaleX(-1)';video.style.transformOrigin='center';}
 video.autoplay=true;video.muted=true;video.playsInline=true;video.setAttribute('playsinline','');video.setAttribute('webkit-playsinline','');
 Object.assign(empty.style,{position:'absolute',inset:'0',zIndex:'2'});
 Object.assign(preview.style,{position:'absolute',inset:'0',width:'100%',height:'100%',maxWidth:'100%',maxHeight:'100%',objectFit:'contain',zIndex:'3'});
 const actions=$id('vkt-live-actions');
 const changeProduct=$id('vkt-toggle-drawer');changeProduct.hidden=true;changeProduct.style.display='none';
 // Product try-on uses the already selected catalogue item; kiosk mode has no catalogue.
 $id('vkt-product-drawer').hidden=true;$id('vkt-product-drawer').style.display='none';
 $id('vkt-live-toolbar').hidden=true;
 $id('vkt-capture-strip').hidden=true;$id('vkt-capture-strip').style.display='none';
 const variantPicker=$id('vkt-picked-variant');variantPicker.hidden=true;variantPicker.style.display='none';
 const personUpload=$id('vkt-person-upload');personUpload.hidden=true;personUpload.style.display='none';
 
 let stream=null,facing='user',personFile=null,garmentFile=null,mode=kioskMode?'cloth':'catalogue',previewUrl=null,processingPreviewUrl=null,busy=false,cameraRequest=0,resultView=null;
 let products=[],categories=[];
 const variantsFor=p=>(p?.variants||[]).filter(v=>Number(v.stock_quantity)>0);
 function setStatus(message,error=false){status.textContent=message;status.classList.toggle('is-error',error);}
 function showKioskCountdown(value){
  const stage=$id('vkt-live-stage')||overlay.querySelector('.vkt-live-main')||overlay;
  let layer=$id('vkt-kiosk-countdown');
  if(!layer){layer=document.createElement('div');layer.id='vkt-kiosk-countdown';layer.setAttribute('role','status');layer.setAttribute('aria-live','assertive');stage.appendChild(layer);}
  const css={position:'absolute',inset:'0',zIndex:'2147483646',display:'flex',alignItems:'center',justifyContent:'center',visibility:'visible',opacity:'1',background:'rgba(35,8,58,.62)',color:'#fff',fontSize:'clamp(88px,22vw,240px)',fontWeight:'900',lineHeight:'1',textShadow:'0 4px 28px #210638',pointerEvents:'none',borderRadius:'inherit'};
  Object.entries(css).forEach(([key,val])=>layer.style.setProperty(key.replace(/[A-Z]/g,m=>'-'+m.toLowerCase()),val,'important'));
  layer.textContent=String(value);
 }
 function hideKioskCountdown(){const layer=document.getElementById('vkt-kiosk-countdown');if(layer)layer.remove();}
 function showKioskScanner(){
  let scanner=$id('vkt-kiosk-processing');
  if(!scanner){
   scanner=document.createElement('div');scanner.id='vkt-kiosk-processing';scanner.className='vkt-kiosk-processing';
   const source=document.createElement('img');source.className='vkt-kiosk-source-image';source.alt='Selected source photo for Virtual Try-On';source.draggable=false;
   const glow=document.createElement('span');glow.className='vkt-kiosk-scan-glow';glow.setAttribute('aria-hidden','true');
   const stars=document.createElement('span');stars.className='vkt-kiosk-stars';stars.setAttribute('aria-hidden','true');
   for(let i=0;i<36;i++){const star=document.createElement('i');star.style.setProperty('--star-x',(3+Math.random()*94)+'%');star.style.setProperty('--star-y',(4+Math.random()*90)+'%');star.style.setProperty('--star-delay',(Math.random()*1.8)+'s');star.style.setProperty('--star-size',(3+Math.random()*6)+'px');stars.append(star);}
   const rings=document.createElement('span');rings.className='vkt-kiosk-glitter-rings';rings.setAttribute('aria-hidden','true');for(let i=0;i<9;i++){const ring=document.createElement('i');ring.style.setProperty('--ring-x',(5+Math.random()*90)+'%');ring.style.setProperty('--ring-y',(5+Math.random()*90)+'%');ring.style.setProperty('--ring-delay',(Math.random()*2.2)+'s');rings.append(ring);}
   const label=document.createElement('span');label.className='vkt-kiosk-processing-label';label.textContent='Creating your VKT look…';
   scanner.append(source,glow,stars,rings,label);$id('vkt-live-stage').append(scanner);
   if(kioskMode&&!$id('vkt-kiosk-processing-back')){const back=document.createElement('button');back.id='vkt-kiosk-processing-back';back.type='button';back.textContent='←';back.title='Back to live camera';back.setAttribute('aria-label','Back to live camera');back.style.cssText='position:absolute;top:12px;left:12px;z-index:2147483647;width:46px;height:46px;border:0;border-radius:50%;background:#51008d;color:#fff;font-size:28px;font-weight:800;box-shadow:0 3px 14px #0005;cursor:pointer';back.onclick=returnToLive;$id('vkt-live-stage').append(back);}

  }
  const source=scanner.querySelector('.vkt-kiosk-source-image');
  if(source&&processingPreviewUrl)source.src=processingPreviewUrl;
  const processingBack=$id('vkt-kiosk-processing-back');if(processingBack)processingBack.hidden=false;
  const label=scanner.querySelector('.vkt-kiosk-processing-label');if(label)label.textContent='Please wait! generating your look.....';
  scanner.hidden=false;
 }
 function hideKioskScanner(){const scanner=$id('vkt-kiosk-processing');if(scanner)scanner.remove();}
 function stopCamera(){cameraRequest++;if(stream){stream.getTracks().forEach(t=>t.stop());stream=null;}video.pause();video.srcObject=null;$id('vkt-capture-person').disabled=true;$id('vkt-capture-garment').disabled=true;  }
 function close(){stopCamera();if(previewUrl)URL.revokeObjectURL(previewUrl);if(processingPreviewUrl)URL.revokeObjectURL(processingPreviewUrl);overlay.remove();document.removeEventListener('keydown',onKey);}
 function onKey(e){if(e.key==='Escape')close();}
 function updateGenerate(){
  const hasProduct=!!selectedProduct;
  const cameraReady=!!stream&&video.readyState>=2&&video.videoWidth>0;
  $id('vkt-generate').disabled=!cameraReady||(!kioskMode&&!hasProduct)||busy;
 }
 function photoState(){
  $id('vkt-person-state').textContent=personFile?'Photo ready':'Required · full-length photo';
  $id('vkt-garment-state').textContent=garmentFile?'Cloth photo ready':'Spread the cloth clearly in frame';
  $id('vkt-garment-capture').classList.toggle('is-required',mode==='cloth');
  $id('vkt-garment-capture').style.display=mode==='cloth'?'flex':'none';
  const stageTip=$id('vkt-stage-tip');if(stageTip)stageTip.hidden=true;
  updateGenerate();
 }
 function setImage(file,type){
  if(!file)return;
  if(!['image/jpeg','image/png','image/webp'].includes(file.type)){setStatus('Use a JPEG, PNG or WebP image.',true);return;}
  if(file.size>10*1024*1024){setStatus('Each photo must be smaller than 10 MB.',true);return;}
  if(type==='person')personFile=file;else garmentFile=file;
  if(previewUrl)URL.revokeObjectURL(previewUrl);
  previewUrl=URL.createObjectURL(file);preview.src=previewUrl;if(stream){preview.hidden=true;video.hidden=false;}else{preview.hidden=false;video.hidden=true;}empty.hidden=true;
  if(type==='person')setStatus('Your photo is ready.');else setStatus('Your cloth reference is ready.');
  photoState();
 }
 async function startCamera(){
  stopCamera();
  const request=++cameraRequest;
  const emptyTitle=empty.querySelector('strong'),emptyHint=empty.querySelector('small');
  if(!window.isSecureContext||!navigator.mediaDevices?.getUserMedia){
   const message='Camera is unavailable. Open VKT over HTTPS in a supported browser.';
   setStatus(message,true);if(emptyTitle)emptyTitle.textContent='Camera unavailable';if(emptyHint)emptyHint.textContent=message;video.hidden=true;empty.hidden=false;return;
  }
  setStatus('Connecting to camera…');
  if(emptyTitle)emptyTitle.textContent='Connecting to your camera…';
  if(emptyHint)emptyHint.textContent='Please allow camera access if your browser asks.';
  video.hidden=false;video.style.display='block';video.style.visibility='visible';video.style.opacity='1';empty.hidden=false;
  let nextStream=null,lastError=null;
  // Start with mobile-friendly constraints. Some Android phones/WebViews reject
  // portrait 1280x1600 constraints even though their camera is available.
  const attempts=[
   {audio:false,video:{facingMode:{ideal:'user'},width:{ideal:1280},height:{ideal:720}}},
   {audio:false,video:{facingMode:{ideal:'user'}}},
   {audio:false,video:true}
  ];
  try{
   for(const constraints of attempts){
    try{nextStream=await navigator.mediaDevices.getUserMedia(constraints);break;}
    catch(error){lastError=error;if(error.name==='NotAllowedError'||error.name==='PermissionDeniedError'||error.name==='SecurityError'||error.name==='NotFoundError'||error.name==='NotReadableError')throw error;}
   }
   if(!nextStream)throw lastError||new Error('The browser did not provide a camera stream.');
   if(request!==cameraRequest){nextStream.getTracks().forEach(track=>track.stop());return;}
   stream=nextStream;
   video.autoplay=true;video.muted=true;video.playsInline=true;
   video.setAttribute('autoplay','');video.setAttribute('muted','');video.setAttribute('playsinline','');video.setAttribute('webkit-playsinline','');
   video.srcObject=stream;video.hidden=false;video.style.display='block';video.style.visibility='visible';video.style.opacity='1';preview.hidden=true;empty.hidden=true;
   try{await video.play();}catch(playError){console.warn('[VKT] Initial mobile video.play() deferred:',playError);}
   // Some Android browsers resolve getUserMedia before the first decoded frame.
   // Wait for metadata, then explicitly start inline playback.
   if(video.readyState<1||!video.videoWidth){
    await new Promise((resolve,reject)=>{
     let settled=false;
     const finish=(error)=>{if(settled)return;settled=true;video.removeEventListener('loadedmetadata',check);video.removeEventListener('loadeddata',check);video.removeEventListener('canplay',check);clearTimeout(timer);error?reject(error):resolve();};
     const check=()=>{if(video.videoWidth>0&&video.readyState>=2)finish();};
     const timer=setTimeout(()=>finish(new Error('Camera permission was granted, but the browser did not deliver a video frame. Check the site camera permission and close other apps using the camera.')),12000);
     video.addEventListener('loadedmetadata',check);video.addEventListener('loadeddata',check);video.addEventListener('canplay',check);check();
    });
   }
   if(request!==cameraRequest)return;
   try{await video.play();}catch(playError){
    // Retry after metadata is available; useful on mobile Chrome/WebView.
    await new Promise(resolve=>setTimeout(resolve,250));
    try{await video.play();}catch(_){throw new Error('The camera opened, but this browser could not start the live preview. Tap the browser camera permission icon, allow camera access, then reopen the kiosk.');}
   }
   if(!video.videoWidth||video.readyState<2)throw new Error('Camera opened but no live frames are arriving. Check browser camera permission and close other camera apps.');
   stream.getVideoTracks().forEach(track=>{track.onended=()=>{if(request!==cameraRequest)return;stopCamera();video.hidden=true;empty.hidden=false;setStatus('Camera disconnected. Reopen the kiosk to reconnect.',true);if(emptyTitle)emptyTitle.textContent='Camera disconnected';if(emptyHint)emptyHint.textContent=status.textContent;updateGenerate();};});
   $id('vkt-capture-person').disabled=false;$id('vkt-capture-garment').disabled=false;
   $id('vkt-camera-label').textContent='Front camera';
   if(kioskMode){video.style.transform='scaleX(-1)';video.style.transformOrigin='center';}
   setStatus(kioskMode?'Camera ready. Hold the garment in view and tap Capture & Generate Try-On.':'Camera ready. You can generate your try-on.');
   if(emptyTitle)emptyTitle.textContent='Camera ready';if(emptyHint)emptyHint.textContent='Hold the garment in view and capture when ready.';
   updateGenerate();
  }catch(error){
   if(nextStream&&nextStream!==stream)nextStream.getTracks().forEach(track=>track.stop());
   if(request===cameraRequest){
    stopCamera();video.hidden=true;video.style.display='none';empty.hidden=false;
    const messages={
     NotAllowedError:'Camera permission is blocked. In your browser site settings, allow Camera for vktsilksandsarees.in, then reopen Open Kiosk.',
     PermissionDeniedError:'Camera permission is blocked by browser or device settings. Allow Camera for VKT and reopen the kiosk.',
     NotFoundError:'No camera was detected on this device.',
     NotReadableError:'The camera is busy or unavailable. Close other apps using the camera and reopen the kiosk.',
     SecurityError:'Camera access is blocked. Use the HTTPS VKT website and allow camera permission.',
     AbortError:'Camera startup was interrupted. Reopen the kiosk and try again.'
    };
    const message=messages[error.name]||error.message||('Camera could not start ('+(error.name||'unknown error')+').');
    setStatus(message,true);if(emptyTitle)emptyTitle.textContent='Camera not connected';if(emptyHint)emptyHint.textContent=message;
    console.warn('[VKT] Camera startup failed:',error);
   }
  }
 }
 function showGeneratedResult(url,downloadUrl=url){
  const stage=$id('vkt-live-stage');
  let image=$id('vkt-generated-image'),switchButton=$id('vkt-back-live');
  if(!image){image=document.createElement('img');image.id='vkt-generated-image';image.alt='Generated Virtual Try-On result';image.className='vkt-generated-image-overlay';stage.append(image);}
  if(!switchButton){switchButton=document.createElement('button');switchButton.type='button';switchButton.id='vkt-back-live';switchButton.className='vkt-back-live-overlay';switchButton.textContent=kioskMode?'←':'◉ Live Camera';switchButton.setAttribute('aria-label','Back to live camera');switchButton.title='Back to live camera';switchButton.onclick=returnToLive;Object.assign(switchButton.style,{position:'absolute',top:'14px',right:'14px',left:'auto',bottom:'auto',zIndex:'30',display:'inline-flex',visibility:'visible',opacity:'1',alignItems:'center',justifyContent:'center',minHeight:'44px',padding:'10px 18px',border:'0',borderRadius:'999px',background:'#51008d',color:'#fff',fontWeight:'800',fontSize:'clamp(12px,1.5vw,16px)',cursor:'pointer',boxShadow:'0 3px 14px #0004'});stage.append(switchButton);}
  image.src=url;image.hidden=false;switchButton.hidden=false;switchButton.style.display='inline-flex';switchButton.style.visibility='visible';switchButton.style.opacity='1';video.hidden=true;preview.hidden=true;empty.hidden=true;
  let qrWrap=$id('vkt-generated-qr-wrap');
  if(!qrWrap){qrWrap=document.createElement('div');qrWrap.id='vkt-generated-qr-wrap';qrWrap.className='vkt-generated-qr-wrap';qrWrap.style.cssText='position:absolute!important;right:42px!important;bottom:72px!important;left:auto!important;z-index:20!important;display:flex;flex-direction:column;align-items:center;gap:5px;background:#fff;padding:7px;border-radius:12px;box-shadow:0 3px 14px #0003';const qr=document.createElement('img');qr.id='vkt-generated-qr';qr.alt='QR code to download your generated VKT try-on image';qr.style.cssText='width:88px;height:88px;display:block';const label=document.createElement('span');label.textContent='Scan to download';label.style.cssText='font-size:10px;font-weight:700;color:#45122f';qrWrap.append(qr,label);stage.append(qrWrap);}
  let downloadButton=$id('vkt-generated-download');
  if(!downloadButton){downloadButton=document.createElement('a');downloadButton.id='vkt-generated-download';downloadButton.className='vkt-generated-download';downloadButton.textContent='⬇ Download Image';downloadButton.style.cssText='position:absolute;right:42px;bottom:14px;z-index:21;padding:9px 14px;border-radius:20px;background:#6500a5;color:#fff;font-weight:700;font-size:12px;text-decoration:none;box-shadow:0 3px 12px #0003';stage.append(downloadButton);}
  downloadButton.href=url;downloadButton.download='VKT-Virtual-TryOn.jpg';downloadButton.hidden=false;
  qrWrap.hidden=true;
  const jobMatch=String(downloadUrl||'').match(/\/jobs\/(\d+)\/result(?:\?|$)/);
  if(jobMatch){
    api('/virtual-tryon/jobs/'+jobMatch[1]+'/share-link',{method:'POST'}).then(data=>{
      if(!stage.isConnected||!$id('vkt-generated-qr'))return;
      const shareUrl=new URL(data.url,window.location.origin).href;
      qrWrap.hidden=false;qrWrap.querySelector('img').src='https://api.qrserver.com/v1/create-qr-code/?size=180x180&margin=4&data='+encodeURIComponent(shareUrl);
    }).catch(error=>{console.warn('[VKT] Could not create public QR download link:',error);});
  }
  hideKioskScanner();hideKioskCountdown();if(processingPreviewUrl){URL.revokeObjectURL(processingPreviewUrl);processingPreviewUrl=null;}
  setStatus(kioskMode?'Your showroom try-on is ready. Select Back to Live Cam to continue.':'Your VKT Virtual Try-On is ready. Select Live Camera to return to the webcam.');
 }
 async function returnToLive(){
  const image=$id('vkt-generated-image'),switchButton=$id('vkt-back-live'),processingBack=$id('vkt-kiosk-processing-back');if(processingBack)processingBack.hidden=true;
  if(image)image.hidden=true;if(switchButton)switchButton.hidden=true;const qr=$id('vkt-generated-qr-wrap'),download=$id('vkt-generated-download');if(qr)qr.hidden=true;if(download)download.hidden=true;const processing=$id('vkt-kiosk-processing');if(processing)processing.remove();if(processingPreviewUrl){URL.revokeObjectURL(processingPreviewUrl);processingPreviewUrl=null;}
  video.hidden=false;preview.hidden=true;empty.hidden=true;
  if(!stream||!stream.getVideoTracks().some(track=>track.readyState==='live')){setStatus('Reconnecting to your camera…');await startCamera();}
  else{try{if(video.srcObject!==stream)video.srcObject=stream;await video.play();setStatus('Live camera is ready.');}catch(error){setStatus('Camera access is needed. Please allow camera access and try again.',true);}}
 }

 function capture(type){
  if(!video.videoWidth||!video.videoHeight){setStatus('Camera is not ready yet.',true);return;}
  const canvas=document.createElement('canvas');canvas.width=video.videoWidth;canvas.height=video.videoHeight;
  canvas.getContext('2d').drawImage(video,0,0,canvas.width,canvas.height);
  canvas.toBlob(blob=>{if(blob)setImage(new File([blob],type==='person'?'vkt-person.jpg':'vkt-garment.jpg',{type:'image/jpeg'}),type);else setStatus('Could not capture the image. Try again.',true);},'image/jpeg',.92);
 }
 function renderCategories(){
  $id('vkt-category-list').innerHTML=categories.map((c,i)=>'<button type="button" data-category="'+escAttr(c.name)+'" class="'+(i===0?'is-active':'')+'">'+esc(c.name)+'</button>').join('');
  $id('vkt-category-list').querySelectorAll('button').forEach(button=>button.onclick=()=>{ $id('vkt-category-list').querySelectorAll('button').forEach(b=>b.classList.toggle('is-active',b===button));loadProducts(button.dataset.category);});
 }
 async function loadProducts(category){
  const target=$id('vkt-drawer-products');target.innerHTML='<span class="vkt-drawer-loading">Loading collection…</span>';
  try{
   products=await api('/products?category='+encodeURIComponent(category)+'&limit=60');
   selectedProduct=null;selectedVariantId=null;$id('vkt-picked-label').textContent='Select a product to try on';$id('vkt-picked-variant').hidden=true;updateGenerate();
   target.innerHTML='';if(!products.length){target.innerHTML='<p class="vkt-drawer-loading">No products in this category yet.</p>';return;}
   let rendered=0;const batchSize=8;
   const bindTiles=()=>target.querySelectorAll('[data-product-id]').forEach(button=>{if(button.dataset.bound)return;button.dataset.bound='1';button.onclick=()=>{const p=products.find(x=>Number(x.id)===Number(button.dataset.productId));if(!p)return;selectedProduct=p;const available=variantsFor(p);selectedVariantId=available[0]?.id||null;const picker=$id('vkt-picked-variant');picker.innerHTML=available.map(v=>'<option value="'+Number(v.id)+'">'+esc(v.variant_type+': '+v.variant_value)+'</option>').join('');picker.hidden=true;if(selectedVariantId)picker.value=String(selectedVariantId);target.querySelectorAll('.vkt-product-tile').forEach(tile=>tile.classList.toggle('is-selected',tile===button));$id('vkt-picked-label').textContent='Selected: '+p.name;updateGenerate();setStatus(p.name+' selected. Capture your photo to generate the look.');};});
   const renderBatch=()=>{const chunk=products.slice(rendered,rendered+batchSize);if(!chunk.length)return;target.insertAdjacentHTML('beforeend',chunk.map(p=>{const image=(productImages(p)||[])[0]||'';return '<button type="button" class="vkt-product-tile" data-product-id="'+Number(p.id)+'">'+(image?'<img loading="lazy" decoding="async" src="'+escAttr(image)+'" alt="'+escAttr(p.name)+'">':'<span class="vkt-product-no-image">VKT</span>')+'<span>'+esc(p.name)+'</span><small>'+money(productPrice(p))+'</small></button>';}).join(''));rendered+=chunk.length;bindTiles();if(rendered<products.length){const more=document.createElement('button');more.type='button';more.className='vkt-load-more';more.textContent='Load more products';more.onclick=()=>{more.remove();renderBatch();};target.append(more);}};
   renderBatch();
   {const initial=(product&&products.find(item=>Number(item.id)===Number(product.id)))||products.find(item=>variantsFor(item).length)||products[0];if(initial){selectedProduct=initial;const available=variantsFor(initial);selectedVariantId=available.find(v=>Number(v.id)===Number(preferredVariantId))?.id||available[0]?.id||null;const picker=$id('vkt-picked-variant');picker.innerHTML=available.map(v=>'<option value="'+Number(v.id)+'">'+esc(v.variant_type+': '+v.variant_value)+'</option>').join('');picker.hidden=!available.length;if(selectedVariantId)picker.value=String(selectedVariantId);$id('vkt-picked-label').textContent='Selected: '+initial.name;target.querySelector('[data-product-id="'+Number(initial.id)+'"]')?.classList.add('is-selected');updateGenerate();}}
  }catch(error){target.innerHTML='<p class="vkt-drawer-loading">Unable to load products. Please retry.</p>';setStatus(error.message||'Unable to load products.',true);}
 }
 async function loadCatalogue(){
  try{categories=await api('/products/categories');if(!Array.isArray(categories))categories=[];if(!categories.length){$id('vkt-category-list').textContent='No active categories available.';return;}renderCategories();const preferredCategory=categories.find(c=>c.name===product?.category)?.name||categories[0].name;await loadProducts(preferredCategory);}
  catch(error){$id('vkt-category-list').textContent='Unable to load categories.';setStatus(error.message||'Unable to load catalogue.',true);}
 }
 function setMode(next){
  mode=next;overlay.querySelectorAll('[data-mode]').forEach(b=>b.classList.toggle('is-active',b.dataset.mode===mode));
  $id('vkt-product-drawer').classList.toggle('is-hidden',mode==='cloth');
  $id('vkt-toggle-drawer').style.display=mode==='cloth'?'none':'inline-flex';
  const stageTip=$id('vkt-stage-tip');if(stageTip)stageTip.hidden=true;
  photoState();setStatus(mode==='cloth'?'Capture your photo, then capture a separate cloth reference.':'Choose a catalogue product and capture your photo.');
 }
 overlay.querySelector('.vkt-kiosk-close').onclick=close;
 const returnToDashboard=async button=>{
  button.disabled=true;
  try{
   close();setCustomerCatalogueMode(true);hideModal('account');
   const shop=$('#shop');if(!shop)throw new Error('The VKT product catalogue is unavailable.');
   if(!document.querySelector('#shop .product[data-id]'))await load(true);
   shop.scrollIntoView({behavior:'smooth',block:'start'});
   window.setTimeout(()=>$('#vkt-filter-category')?.focus({preventScroll:true}),350);
  }catch(error){button.disabled=false;setStatus(error.message||'Unable to return to the product listing. Please try again.',true);}
 };
 const dashboardButton=overlay.querySelector('.vkt-kiosk-dashboard');if(dashboardButton)dashboardButton.onclick=event=>returnToDashboard(event.currentTarget);
 if(kioskMode){
  const home=document.createElement('button');home.type='button';home.className='vkt-kiosk-live-home';home.title='Back to products';home.setAttribute('aria-label','Back to products');
  home.innerHTML='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M19 12H5m7-7-7 7 7 7" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  home.onclick=event=>returnToDashboard(event.currentTarget);$id('vkt-live-stage').append(home);
 }
 overlay.addEventListener('click',e=>{if(e.target===overlay)close();});document.addEventListener('keydown',onKey);
 if(!kioskMode){
  const backProduct=$id('vkt-back-product');
  backProduct.hidden=false;
  backProduct.onclick=()=>{
   if(busy)return;
   close();
   showProductDetails(product);
  };
 }else{$id('vkt-back-product').hidden=true;}
 $id('vkt-toggle-drawer').onclick=()=>$id('vkt-product-drawer').classList.toggle('is-collapsed');
 $id('vkt-drawer-close').onclick=()=>$id('vkt-product-drawer').classList.add('is-collapsed');
 $id('vkt-picked-variant').onchange=e=>{selectedVariantId=e.target.value?Number(e.target.value):null;};
 $id('vkt-capture-person').onclick=()=>capture('person');$id('vkt-capture-garment').onclick=()=>capture('garment');
 $id('vkt-person-upload').onchange=e=>setImage(e.target.files?.[0],'person');
 $id('vkt-garment-upload').onchange=e=>setImage(e.target.files?.[0],'garment');
 
 $id('vkt-kiosk-history').onclick=async()=>{try{const user=await api('/auth/me');close();await showCustomerDashboard(user);document.querySelector('#account [data-tab="tryon"]')?.click();}catch(error){setStatus(error.message||'Unable to open Try-On History.',true);}};
 $id('vkt-generate').onclick=async()=>{
  if(busy)return;
  if(!stream||!stream.getVideoTracks().some(track=>track.readyState==='live')){setStatus('Connecting to your camera…');await startCamera();if(!stream||!video.videoWidth){setStatus('Camera is not ready yet. Check camera permission and try again.',true);return;}}
  if(video.readyState<2||!video.videoWidth){setStatus('Camera is warming up. Please try Generate Try-On again in a moment.',true);updateGenerate();return;}
  busy=true;updateGenerate();
  setStatus(kioskMode?'Please wait! generating your look.....':'Please wait, I am generating image ....');
  // Keep the progress message in the modal status area only; the scanner already
  // displays its own processing label inside the preview.
  try{
   for(let seconds=3;seconds>0;seconds--){showKioskCountdown(seconds);setStatus('Please wait, I am generating image ....');await new Promise(resolve=>setTimeout(resolve,1000));}
   hideKioskCountdown();
   if(!stream||!video.videoWidth)throw new Error('Camera disconnected before capture. Please reconnect and try again.');
   const captured=await new Promise((resolve,reject)=>{const canvas=document.createElement('canvas');canvas.width=video.videoWidth;canvas.height=video.videoHeight;canvas.getContext('2d').drawImage(video,0,0,canvas.width,canvas.height);canvas.toBlob(blob=>blob?resolve(new File([blob],'vkt-person.jpg',{type:'image/jpeg'})):reject(new Error('Could not capture your photo. Please try again.')),'image/jpeg',.92);});
   personFile=captured;
   // Freeze the captured frame using the existing preview image element; keep it in the webcam viewport.
   if(processingPreviewUrl)URL.revokeObjectURL(processingPreviewUrl);
   processingPreviewUrl=URL.createObjectURL(captured);
   preview.src=processingPreviewUrl;preview.hidden=false;video.hidden=true;empty.hidden=true;
   showKioskScanner();
   setStatus('Please wait, I am generating image ....');
  }catch(error){busy=false;updateGenerate();setStatus(error.message||'Unable to capture photo.',true);return;}
  updateGenerate();setStatus('Please wait, I am generating image ....');
  const data=new FormData();data.append('consent','true');data.append('person_image',personFile);
  if(kioskMode){data.append('kiosk_mode','true');}
  else{data.append('kiosk_mode','false');data.append('product_id',String(selectedProduct.id));if(selectedVariantId)data.append('variant_id',String(selectedVariantId));}
  try{
   const response=await fetch(API+'/virtual-tryon/jobs',{method:'POST',headers:{Authorization:'Bearer '+token},body:data});
   const result=await response.json().catch(()=>({}));if(!response.ok)throw new Error(result.detail||'Virtual Try-On could not be queued.');
   let state=result.status||'queued',completedJob=result;
   for(let attempt=0;attempt<180;attempt++){
    if(state==='completed')break;if(state==='failed')throw new Error('Virtual Try-On could not complete. Please try again.');
    if(state==='expired')throw new Error('This Try-On result has expired. Please create a new one.');
    setStatus('Please wait, I am generating image ....');
    await new Promise(resolve=>setTimeout(resolve,2000));
    const job=await api('/virtual-tryon/jobs/'+encodeURIComponent(result.job_id));
    completedJob={...completedJob,...job};state=job.status;
    if(state==='retrying'){setStatus(job.message||'A provider is temporarily unavailable. VKT is retrying your try-on automatically.');continue;}
    if(state==='failed')throw new Error(job.message||'Virtual Try-On failed.');
    if(state==='expired'||state==='deleted')throw new Error(job.message||'This Try-On result is no longer available. Please create a new one.');
   }
   if(state!=='completed'){setStatus('Your Try-On is still processing. Find it in My Account → Try-On History.');return;}
   const finalResultUrl=completedJob.result_url||completedJob.image_url||result.result_url;
   if(!finalResultUrl||/vkt-brand-logo|brand-logo|placeholder/i.test(finalResultUrl))throw new Error('The job completed but its result URL is missing. Open Try-On History or contact VKT support.');
   // API paths are root-relative (/api/v1/...). Resolve against the storefront
  // origin, not the relative API prefix, otherwise URL() throws on browsers.
  const resolvedResultUrl=new URL(finalResultUrl,window.location.origin).href;
   const imageResponse=await fetch(resolvedResultUrl,{headers:{Authorization:'Bearer '+token}});
   if(!imageResponse.ok)throw new Error('The generated image could not be loaded.');
   const blob=await imageResponse.blob();
   if(!blob.type.startsWith('image/'))throw new Error('The Try-On service did not return a valid generated image.');
   if(previewUrl)URL.revokeObjectURL(previewUrl);previewUrl=URL.createObjectURL(blob);
   showGeneratedResult(previewUrl,resolvedResultUrl);
   const providerLabel=completedJob.provider==='GPT'?(completedJob.model||'GPT Image 2.6'):completedJob.provider==='Pruna AI'?'Pruna AI':'AI provider';
   setStatus('Your VKT Virtual Try-On is ready and saved to your history. Generated using '+providerLabel+'.');
  }catch(error){setStatus(error.message||'Virtual Try-On failed. Please try again.',true);}
  finally{hideKioskCountdown();if($id('vkt-generated-image')&&!$id('vkt-generated-image').hidden){hideKioskScanner();const back=$id('vkt-kiosk-processing-back');if(back)back.hidden=true;}else if(kioskMode){const scanner=$id('vkt-kiosk-processing'),label=scanner?.querySelector('.vkt-kiosk-processing-label');if(scanner){scanner.hidden=false;if(label&&status.classList.contains('is-error'))label.textContent=status.textContent||'Try-On could not finish. Go back and try again.';}const back=$id('vkt-kiosk-processing-back');if(back)back.hidden=false;}else{hideKioskScanner();}busy=false;updateGenerate();}
 };
 if(!kioskMode)setStatus('Selected garment: '+(selectedProduct?.name||'Selected product')+'. Connecting camera…');
 // Start immediately on opening. Previously granted browser/device permission is reused.
 startCamera();photoState();
}
function showCart(){
 if(!token){login();return;}
 const cartButton=$('.cart-tool');setBusy(cartButton,true,'Loading cart…');api('/cart').then(c=>{
  const rows=c.items||[],box=$('#cart .modal');if(!box)return;
  box.innerHTML='<button class="x" data-cart-close="true">×</button><h2>Your Cart</h2>'+(rows.length?'<div class="vkt-cart-list">'+rows.map(i=>'<article class="vkt-cart-item">'+(i.image?'<img class="vkt-cart-image" src="'+esc(cartImageUrl(i.image))+'" alt="'+esc(i.name)+'" loading="lazy">':'<div class="vkt-cart-image vkt-cart-no-image">VKT</div>')+'<div class="vkt-cart-info"><strong>'+esc(i.name)+'</strong>'+(i.variant?'<small>'+esc(i.variant)+'</small>':'')+'<small>'+esc(i.pricing_mode||'retail').toUpperCase()+'</small><div class="vkt-cart-quantity"><button type="button" class="vkt-qty-change" data-id="'+i.id+'" data-quantity="'+Math.max(1,Number(i.quantity)-1)+'">−</button><input type="number" min="1" value="'+Number(i.quantity)+'" class="vkt-qty-input" data-id="'+i.id+'" aria-label="Quantity for '+esc(i.name)+'"><button type="button" class="vkt-qty-change" data-id="'+i.id+'" data-quantity="'+(Number(i.quantity)+1)+'">+</button></div><b>'+money(i.line_total)+'</b></div><button class="vkt-remove" data-id="'+i.id+'">Remove</button></article>').join('')+'</div>':'<p>Your cart is currently empty.</p>')+'<p class="vkt-cart-delivery">Delivery fee: '+money(c.shipping_fee||0)+'</p><h3>Total: '+money(c.grand_total)+'</h3>'+(rows.length?'<button class="btn" id="vkt-checkout">Continue to Checkout</button>':'')+'<button class="btn" data-cart-close="true">Continue shopping</button>';

   $$('[data-cart-close]',box).forEach(b=>b.addEventListener('click',()=>hideModal('cart')));
  const updateCartQuantity=async(id,quantity,control)=>{const n=Number(quantity);if(!Number.isInteger(n)||n<1){note('Enter a quantity of at least 1.');return;}control.disabled=true;try{await api('/cart/items/'+id,{method:'PATCH',body:JSON.stringify({quantity:n})});note('Cart quantity updated.');await refreshCartBadge();showCart();}catch(error){note(error.message||'Unable to update quantity.');control.disabled=false;}};
  $$('.vkt-qty-change',box).forEach(b=>b.onclick=()=>updateCartQuantity(b.dataset.id,b.dataset.quantity,b));
  $$('.vkt-qty-input',box).forEach(input=>input.addEventListener('change',()=>updateCartQuantity(input.dataset.id,input.value,input)));
  $$('.vkt-remove',box).forEach(b=>b.onclick=async()=>{if(!confirmStoreAction('Remove this product from your cart?'))return;try{await api('/cart/items/'+b.dataset.id,{method:'DELETE'});await refreshCartBadge();showCart();}catch(e){note(e.message);}});
  $('#vkt-checkout')?.addEventListener('click',async()=>{const button=$('#vkt-checkout');if(!button||button.disabled)return;button.disabled=true;button.textContent='Opening checkout…';try{await showCheckout();}finally{button.disabled=false;}});showModal('cart');
 }).catch(e=>note(e.message)).finally(()=>setBusy(cartButton,false));
}
function addressForm(){
 return '<h3>New delivery address</h3><div class="vkt-new-address-fields vkt-checkout-address-grid">'+[['full_name','Full name','text','name'],['phone','Mobile number','tel','tel'],['address_line1','Address line 1','text','address-line1'],['address_line2','Address line 2 (optional)','text','address-line2'],['city','City','text','address-level2'],['state','State','text','address-level1'],['postal_code','PIN code','text','postal-code'],['country','Country','text','country-name']].map(([name,label,type,autocomplete])=>'<label class="vkt-checkout-field"><input name="'+name+'" placeholder=" " '+(name==='country'?'value="India" ':'')+(name==='address_line2'?'':'required ')+'type="'+type+'" maxlength="'+(name==='phone'?30:name==='address_line1'||name==='address_line2'?250:name==='full_name'?160:100)+'" autocomplete="'+autocomplete+'"><span>'+label+'</span></label>').join('')+'<label class="vkt-save-address-choice"><input name="save_address" type="checkbox" value="true" checked> <span>Save this address for future orders</span></label></div>';
}
async function ensureRazorpay(){
 if(window.Razorpay)return;
 await new Promise((resolve,reject)=>{
  const existing=document.querySelector('script[data-vkt-razorpay]');
  if(existing){existing.addEventListener('load',resolve,{once:true});existing.addEventListener('error',reject,{once:true});return;}
  const script=document.createElement('script');script.src='https://checkout.razorpay.com/v1/checkout.js';script.async=true;script.dataset.vktRazorpay='1';script.onload=resolve;script.onerror=()=>reject(new Error('Unable to load secure payment window. Please try again.'));document.head.append(script);
 });
 if(!window.Razorpay)throw Error('Online payment window is unavailable.');
}
async function launchRazorpay(order,box,button){
 const showPaymentRecovery=(reason)=>{
  box.innerHTML='<h2>Payment was not completed</h2><p>'+esc(reason||'Your payment could not be completed.')+'</p><p>Your products are still saved in your cart. You can retry online payment or switch this order to Cash on Delivery.</p><button class="btn" id="vkt-retry-online">Retry Online Payment</button><button class="btn" id="vkt-switch-cod" type="button">Continue with Cash on Delivery</button><button class="btn" id="vkt-return-cart" type="button">Return to Cart</button>';
  const retry=$('#vkt-retry-online'),cod=$('#vkt-switch-cod');
  retry?.addEventListener('click',()=>{if(confirmStoreAction('Retry the online payment for this order?'))launchRazorpay(order,box,retry);});
  cod?.addEventListener('click',async()=>{
   if(!confirmStoreAction('Switch this order to Cash on Delivery?'))return;
   cod.disabled=true;cod.textContent='Updating order…';
   try{
    const result=await api('/payments/orders/'+order.order_id+'/cod',{method:'POST'});
    refreshCartBadge();
    box.innerHTML='<h2>Order placed successfully</h2><p>Order number: <strong>'+esc(result.order_number)+'</strong></p><p>Cash on Delivery · '+money(result.grand_total)+'</p><p>Your order is confirmed. You can track it from My Account → My Orders.</p><button class="btn" id="vkt-cod-close">Continue shopping</button>';
    $('#vkt-cod-close')?.addEventListener('click',()=>hideModal('cart'));
   }catch(error){note(error.message||'Unable to switch this order to Cash on Delivery.');cod.disabled=false;cod.textContent='Continue with Cash on Delivery';}
  });
  $('#vkt-return-cart')?.addEventListener('click',()=>showCart());
 };
 try{
  await ensureRazorpay();
  const gateway=await api('/payments/orders/'+order.order_id+'/razorpay',{method:'POST'});
  const options={
   key:gateway.key_id,amount:gateway.amount,currency:gateway.currency,
   name:'VKT Silks & Sarees',description:'Order '+gateway.order_number,
   order_id:gateway.razorpay_order_id,
   handler:async response=>{
    try{
     const verified=await api('/payments/verify',{method:'POST',body:JSON.stringify(response)});
     box.innerHTML='<h2>Payment submitted successfully</h2><p>Order number: <strong>'+esc(order.order_number)+'</strong></p><p>Payment verification is being completed securely. Your order status will update automatically after gateway confirmation.</p><p>Reference: '+esc(response.razorpay_payment_id)+'</p><button class="btn" onclick="hideModal(\'cart\')">Continue shopping</button>';
     note(verified.status==='paid'?'Payment received.':'Payment verification pending. Please check My Orders shortly.');
     // Cart rows are cleared by the capture webhook; refresh only after it has had time to process.
     setTimeout(()=>refreshCartBadge(),2500);
    }catch(err){box.innerHTML='<h2>Payment verification pending</h2><p>We received a payment response, but could not confirm it yet. Do not pay again immediately.</p><p>Order: '+esc(order.order_number)+'</p><p>'+esc(err.message)+'</p><button class="btn" id="vkt-payment-status">Check My Orders</button>';$('#vkt-payment-status').onclick=()=>{hideModal('cart');note('Open My Account → My Orders to check the latest payment status.');};}
   },
   modal:{ondismiss:()=>{showPaymentRecovery('Payment window closed before payment was completed. Your products remain saved.');}},
   prefill:{name:order.shipping_address?.full_name||'',contact:order.shipping_address?.phone||''},
   notes:{order_number:order.order_number},
   theme:{color:'#8e174b'}
  };
  const checkout=new window.Razorpay(options);
  checkout.on('payment.failed',response=>{
   const reason=response.error?.description||response.error?.reason||'Payment was not completed.';
   showPaymentRecovery(reason);
  });
  checkout.on('modal.ondismiss',()=>{
   showPaymentRecovery('Payment window closed before payment was completed. Your products remain saved.');
  });
  checkout.open();
 }catch(e){showPaymentRecovery(e.message||'Unable to start online payment. Your cart has been kept unchanged.');}
}
async function showCheckout(){
 try{
  const [addresses,initialCart]=await Promise.all([api('/account/addresses'),api('/cart')]),box=$('#cart .modal');if(!box)return;
  const options=addresses.map(x=>'<option value="'+x.id+'" '+(x.is_default?'selected':'')+'>'+esc(x.full_name)+' — '+esc(x.address_line1)+', '+esc(x.city)+' '+esc(x.postal_code)+'</option>').join('');
  const hasSaved=addresses.length>0;
  box.innerHTML='<button class="x" onclick="hideModal(\'cart\')">×</button><h2>Delivery & Payment</h2><section id="vkt-checkout-items" class="vkt-checkout-items"></section><form id="vkt-checkout-form">'+
   (hasSaved?'<section class="vkt-saved-address-choice"><h3>Choose delivery address</h3><label>Saved addresses<select id="vkt-checkout-address" name="address_id" required>'+options+'</select></label></section>':'<p class="vkt-checkout-hint">Add your delivery address to continue. You can save it to your account for next time.</p>')+
   '<button class="vkt-add-new-address" id="vkt-add-new-address" type="button">'+(hasSaved?'＋ Add another delivery address':'＋ Enter delivery address')+'</button>'+
   '<section id="vkt-new-address-wrap" '+(hasSaved?'hidden':'')+'>'+addressForm()+(hasSaved?'<button class="vkt-cancel-new-address" id="vkt-cancel-new-address" type="button">Use saved address instead</button>':'')+'</section>'+
   '<div class="vkt-checkout-extras"><label class="vkt-checkout-notes"><textarea name="customer_notes" maxlength="1000" aria-label="Order notes (optional)" placeholder="Order notes (optional) — delivery instructions"></textarea></label>'+
   '<div class="vkt-coupon-box"><div class="vkt-coupon-row"><input id="vkt-coupon-code" type="text" maxlength="40" aria-label="Coupon code" placeholder="Coupon code" autocomplete="off"><button type="button" id="vkt-apply-coupon">Apply</button></div><p id="vkt-coupon-message" role="status" aria-live="polite"></p></div></div>'+
   '<fieldset class="vkt-payment-choice"><legend>Choose payment method</legend><label><input type="radio" name="payment_method" value="razorpay" checked> Pay Online · UPI, Cards, Netbanking & Wallets</label><label><input type="radio" name="payment_method" value="cod"> Cash on Delivery</label></fieldset>'+
   '<button class="btn" type="submit" id="vkt-place-order">Continue to Payment</button></form>';
  function checkoutSelectedVariantMedia(item){
   const colour=String(item.selected_colour||'').trim();
   const image=item.selected_variant_image?cartImageUrl(item.selected_variant_image):(item.variant_image?cartImageUrl(item.variant_image):(item.selected_colour_image?cartImageUrl(item.selected_colour_image):(item.image?cartImageUrl(item.image):'')));
   return {colour,image};
  }
  const checkoutItems=$('#vkt-checkout-items');
  const renderCheckoutItems=cart=>{
   const rows=cart.items||[];
   const productSubtotal=Number(cart.grand_total||0)-Number(cart.shipping_fee||0)-Number(cart.tax_total||0);
   const itemMarkup=rows.map(item=>{
    const quantity=Math.max(1,Number(item.quantity||1));
    const original=Number(item.base_product_price??item.unit_price??0);
    const variant=Number(item.variant_extra_price||0),colourExtra=Number(item.selected_colour_extra_price||0);
    const campaign=Number(item.campaign_discount||0),bulk=Number(item.bulk_discount_amount||0);
    const preDiscount=original+variant;
    const finalUnit=Number(item.final_unit_price??(preDiscount-campaign-bulk));
    const gstRate=Number(item.gst_percentage||0),gst=Number(item.gst_amount||0);
    const variantMedia=checkoutSelectedVariantMedia(item);
    return '<article class="vkt-checkout-item">'+(variantMedia.image?'<img src="'+esc(variantMedia.image)+'" alt="'+esc(item.name+(variantMedia.colour?' · '+variantMedia.colour:''))+'">':'<div class="vkt-checkout-item-image">VKT</div>')+
     '<div class="vkt-checkout-item-copy"><div class="vkt-checkout-item-heading"><strong>'+esc(item.name)+'</strong><small>'+esc(item.pricing_mode||'retail').toUpperCase()+'</small></div>'+
     ((item.selected_colour||item.selected_variant_label||item.variant)?'<div class="vkt-checkout-selected-preferences"><strong>Selected options:</strong> '+esc([...new Set([item.selected_colour?'Colour: '+item.selected_colour:'',item.selected_variant_label||item.variant||''].filter(Boolean))].join(' · '))+'</div>':'')+
     '<div class="vkt-checkout-pricing"><div class="vkt-checkout-price-row"><span>Original price</span><strong>'+money(original)+'</strong></div>'+
     (variant>0?'<div class="vkt-checkout-price-row"><span>Size / variant extra</span><strong>+'+money(variant)+'</strong></div>':'')+(colourExtra>0?'<div class="vkt-checkout-price-row"><span>Colour extra</span><strong>+'+money(colourExtra)+'</strong></div>':'')+
     (campaign>0?'<div class="vkt-checkout-price-row is-discount"><span>Campaign discount</span><strong>−'+money(campaign)+'</strong></div>':'')+
     (bulk>0?'<div class="vkt-checkout-price-row is-discount"><span>Bulk discount</span><strong>−'+money(bulk)+'</strong></div>':'')+
     '<div class="vkt-checkout-price-row is-final"><span>Selling price</span><strong>'+money(finalUnit)+'</strong></div>'+
     '<div class="vkt-checkout-price-row is-gst"><span>GST ('+gstRate+'%)</span><strong>'+money(gst)+'</strong></div></div>'+
     '<div class="vkt-checkout-quantity"><button type="button" aria-label="Decrease quantity" data-checkout-qty="'+item.id+'" data-next="'+Math.max(1,quantity-1)+'">−</button><input type="number" min="1" value="'+quantity+'" data-checkout-input="'+item.id+'" aria-label="Quantity for '+esc(item.name)+'"><button type="button" aria-label="Increase quantity" data-checkout-qty="'+item.id+'" data-next="'+(quantity+1)+'">+</button></div></div>'+
     '<div class="vkt-checkout-item-total"><small>Line total</small><strong>'+money(item.line_total)+'</strong></div></article>';
   }).join('');
   checkoutItems.innerHTML='<h3>Order items ('+rows.length+')</h3>'+(rows.length?itemMarkup:'<p>Your cart is empty.</p>')+
    '<div class="vkt-checkout-totals"><div class="vkt-checkout-total-row"><span>Products subtotal</span><strong>'+money(productSubtotal)+'</strong></div>'+
    '<div class="vkt-checkout-total-row"><span>GST</span><strong>'+money(cart.tax_total||0)+'</strong></div>'+
    '<div class="vkt-checkout-total-row"><span>Delivery fee</span><strong>'+money(cart.shipping_fee||0)+'</strong></div>'+
    '<div class="vkt-checkout-total-row is-grand"><span>Order total</span><strong>'+money(cart.grand_total)+'</strong></div></div>';
   checkoutItems.querySelectorAll('[data-checkout-qty]').forEach(button=>button.addEventListener('click',()=>changeCheckoutQuantity(button.dataset.checkoutQty,button.dataset.next,button)));
   checkoutItems.querySelectorAll('[data-checkout-input]').forEach(input=>input.addEventListener('change',()=>changeCheckoutQuantity(input.dataset.checkoutInput,input.value,input)));
  };
  const changeCheckoutQuantity=async(id,value,control)=>{
   const quantity=Number(value);if(!Number.isInteger(quantity)||quantity<1){note('Quantity must be at least 1.');return;}control.disabled=true;
   try{await api('/cart/items/'+id,{method:'PATCH',body:JSON.stringify({quantity})});renderCheckoutItems(await api('/cart'));await refreshCartBadge();note('Checkout quantity updated.');}
   catch(error){note(error.message||'Unable to update checkout quantity.');control.disabled=false;}
  };
  renderCheckoutItems(initialCart);
  const form=$('#vkt-checkout-form'),newWrap=$('#vkt-new-address-wrap'),addressSelect=$('#vkt-checkout-address');let cachedNewAddress=null;
  // Disable hidden required address fields: mobile browsers can otherwise block submit silently.
  const setNewAddressMode=active=>{
   newWrap.hidden=!active;
   newWrap.querySelectorAll('input[name],select[name],textarea[name]').forEach(input=>{
    if(input.name==='save_address'){input.disabled=!active;return;}
    input.disabled=!active;
    if(input.name!=='address_line2')input.required=active;
   });
   if(addressSelect)addressSelect.disabled=active;
  };
  setNewAddressMode(!hasSaved);
  form.noValidate=true;
  let appliedCoupon=null;
  const couponInput=$('#vkt-coupon-code'),couponMessage=$('#vkt-coupon-message'),couponButton=$('#vkt-apply-coupon');
  couponInput?.addEventListener('input',()=>{appliedCoupon=null;if(couponMessage)couponMessage.textContent='Apply the edited code to use it.';});
  couponButton?.addEventListener('click',async()=>{
   const code=(couponInput?.value||'').trim();if(!code){couponMessage.textContent='Enter a coupon code.';return;}
   couponButton.disabled=true;couponMessage.textContent='Checking coupon…';
   try{
    const result=await api('/coupons/validate',{method:'POST',body:JSON.stringify({code})});
    appliedCoupon={code:result.code,discount_amount:Number(result.discount_amount)};
    couponMessage.textContent=result.code+' applied · You save '+money(result.discount_amount)+'. Order total after coupon: '+money(result.grand_total)+'.';
   }catch(error){appliedCoupon=null;couponMessage.textContent=error.message;}
   finally{couponButton.disabled=false;}
  });
  $('#vkt-add-new-address').onclick=()=>{setNewAddressMode(true);const button=$('#vkt-add-new-address');button.textContent='Adding a new delivery address';button.disabled=true;};
  $('#vkt-cancel-new-address')?.addEventListener('click',()=>{setNewAddressMode(false);const button=$('#vkt-add-new-address');button.textContent='＋ Add another delivery address';button.disabled=false;});
  const placeOrder=async(payload,method,deliveryAddress)=>{
   const button=$('#vkt-place-order');if(button){button.disabled=true;button.textContent='Placing order…';}
   try{
    const order=await api(method==='cod'?'/checkout/cod':'/checkout/razorpay',{method:'POST',body:JSON.stringify(payload)});
    if(method==='cod'){
     box.innerHTML='<h2>Order placed successfully</h2><p>Order number: <strong>'+esc(order.order_number)+'</strong></p><p>Cash on Delivery · '+money(order.grand_total)+'</p><p>Your order is confirmed. You can track it from My Account → My Orders.</p><button class="btn" id="vkt-cod-done">Continue shopping</button>';
     $('#vkt-cod-done')?.addEventListener('click',()=>hideModal('cart'));
     await refreshCartBadge();note('Your Cash on Delivery order has been placed.');return;
    }
    box.innerHTML='<h2>Order created</h2><p>Order number: <strong>'+esc(order.order_number)+'</strong></p><p>Total: '+money(order.grand_total)+'</p><p id="vkt-payment-help" role="status">Preparing secure payment…</p><button class="btn" id="vkt-pay-now">Pay Securely with Razorpay</button><button class="btn" id="vkt-cancel-pay" type="button">Close</button>';
    const pay=$('#vkt-pay-now');pay.onclick=()=>launchRazorpay({...order,shipping_address:deliveryAddress},box,pay);
    $('#vkt-payment-help').textContent='Your items are reserved for 15 minutes while payment is completed.';
    await launchRazorpay({...order,shipping_address:deliveryAddress},box,pay);
    const n=$('#count');if(n)n.textContent='0';
    $('#vkt-cancel-pay').onclick=()=>hideModal('cart');
   }catch(err){const message=err.message||'Unable to place order.';if(typeof setCheckoutStatus==='function')setCheckoutStatus('',true);note(message);if(button){button.disabled=false;button.textContent='Try Again';}}
  };
  let checkoutSubmitting=false;
  const submitButton=$('#vkt-place-order');
  const selectedPaymentMethod=()=>form.querySelector('input[name="payment_method"]:checked')?.value||'razorpay';
  const checkoutButtonLabel=()=>selectedPaymentMethod()==='cod'?'Order Now':'Continue to Payment';
  const syncCheckoutButtonLabel=()=>{if(submitButton&&!checkoutSubmitting){submitButton.textContent=checkoutButtonLabel();}};
  form.querySelectorAll('input[name="payment_method"]').forEach(radio=>radio.addEventListener('change',syncCheckoutButtonLabel));
  syncCheckoutButtonLabel();
  const checkoutStatus=document.createElement('p');
  checkoutStatus.id='vkt-checkout-status';
  checkoutStatus.setAttribute('role','status');
  checkoutStatus.setAttribute('aria-live','polite');
  checkoutStatus.className='vkt-checkout-status';
   checkoutStatus.style.cssText='display:none;position:fixed;inset:0;z-index:2147482500;margin:0;place-content:center;text-align:center;background:#fffdf8f2;color:#74143d;font-size:22px;font-weight:700;';
  submitButton?.insertAdjacentElement('afterend',checkoutStatus);
  const setCheckoutStatus=(message,isError=false)=>{
   if(checkoutStatus){checkoutStatus.textContent=message;checkoutStatus.dataset.state=isError?'error':'info';checkoutStatus.style.display=message&&!isError?'grid':'none';}
  };
  // Bridge touch/click activation explicitly to form submission on mobile browsers.
  submitButton?.addEventListener('click',event=>{
   event.preventDefault();
   if(checkoutSubmitting)return;
   if(typeof form.requestSubmit==='function')form.requestSubmit(submitButton);
   else form.dispatchEvent(new Event('submit',{bubbles:true,cancelable:true}));
  });
  form.addEventListener('submit',async e=>{
   e.preventDefault();
   if(checkoutSubmitting)return;
   checkoutSubmitting=true;
   const submitButton=$('#vkt-place-order');
   setCheckoutStatus('Processing…');
   if(submitButton){submitButton.disabled=true;submitButton.textContent='Processing…';}
   // Validate only active, visible controls. Hidden address panels must never block checkout.
   const invalid=[...form.querySelectorAll('input,select,textarea')].find(field=>{
    if(field.disabled||field.type==='radio')return false;
    const activeAddressField=field.closest('#vkt-new-address-wrap');
    if(activeAddressField&&(newWrap.hidden||!activeAddressField.contains(field)))return false;
    return field.willValidate&&!field.checkValidity()&&field.getClientRects().length>0;
   });
   if(invalid){checkoutSubmitting=false;setCheckoutStatus('',true);if(submitButton){submitButton.disabled=false;submitButton.textContent=checkoutButtonLabel();}invalid.reportValidity();invalid.scrollIntoView({behavior:'smooth',block:'center'});invalid.focus({preventScroll:true});return;}
   const paymentChoice=form.querySelector('input[name="payment_method"]:checked');
   if(!paymentChoice){checkoutSubmitting=false;setCheckoutStatus('',true);if(submitButton){submitButton.disabled=false;submitButton.textContent=checkoutButtonLabel();}return;}
   const fd=new FormData(form),method=fd.get('payment_method'),notes=fd.get('customer_notes')||'';
   let payload={customer_notes:notes,...(appliedCoupon?{coupon_code:appliedCoupon.code}:{})},deliveryAddress=null;
   try{
    if(!newWrap.hidden){
     const data={full_name:fd.get('full_name'),phone:fd.get('phone'),address_line1:fd.get('address_line1'),address_line2:fd.get('address_line2')||'',city:fd.get('city'),state:fd.get('state'),postal_code:fd.get('postal_code'),country:fd.get('country')||'India',is_default:false};
     if(fd.get('save_address')==='true'){
      const draftKey=JSON.stringify(data);
      if(!cachedNewAddress||cachedNewAddress.draftKey!==draftKey){
       const saved=await api('/account/addresses',{method:'POST',body:JSON.stringify(data)});
       cachedNewAddress={draftKey,saved};
      }
      payload.address_id=Number(cachedNewAddress.saved.id);deliveryAddress=cachedNewAddress.saved;
     }else{
      payload.shipping_address=data;deliveryAddress=data;
     }
    }else{
     const id=Number(fd.get('address_id'));if(!id)throw Error('Choose a delivery address or add a new one.');
     payload.address_id=id;deliveryAddress=addresses.find(x=>x.id===id)||null;
    }
    setCheckoutStatus(method==='cod'?'Placing your Cash on Delivery order…':'Creating your order and opening secure payment…');
    await placeOrder(payload,method,deliveryAddress);
   }catch(err){const message=err.message||'Unable to continue checkout.';setCheckoutStatus('',true);note(message);const button=$('#vkt-place-order');if(button){button.disabled=false;button.textContent='Try Again';}}
   finally{setCheckoutStatus('',true);checkoutSubmitting=false;const button=$('#vkt-place-order');if(button&&button.textContent==='Processing…'){button.disabled=false;button.textContent=checkoutButtonLabel();}}
  });
 }catch(e){note(e.message);}
}

async function renderPublishedCMSSections(){
 try{
  const sections=await api('/storefront/homepage');
  const popup=(Array.isArray(sections)?sections:[]).find(item=>item.section_type==='custom_html');
  if(!popup||document.querySelector('.vkt-cms-popup-overlay'))return;
  const data=popup.section_data||{},overlay=document.createElement('div');
  overlay.className='vkt-cms-popup-overlay';overlay.setAttribute('role','dialog');overlay.setAttribute('aria-modal','true');overlay.setAttribute('aria-label',popup.title||'VKT announcement');
  overlay.innerHTML='<div class="vkt-cms-popup-backdrop"></div><div class="vkt-cms-popup-panel"><button type="button" class="vkt-cms-popup-close" aria-label="Close popup">×</button><iframe title="VKT announcement" sandbox="allow-scripts allow-forms allow-popups"></iframe></div>';
  const frame=overlay.querySelector('iframe');
  const css=String(data.css||'').split('<'+'/style').join('<'+'\\/style');
  const js=String(data.javascript||'').split('<'+'/script').join('<'+'\\/script');
  frame.srcdoc='<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><style>html,body{margin:0;padding:0}\n.vkt-terms-consent{display:flex;align-items:flex-start;gap:9px;margin:12px 0;font-size:13px;line-height:1.5;color:var(--text,#4b3b32)}.vkt-terms-consent input{width:17px;height:17px;flex:0 0 17px;margin:2px 0 0;accent-color:#286b45}.vkt-terms-consent a{color:#286b45;text-decoration:underline;font-weight:600}\n\n.vkt-order-date-filter{display:grid;grid-template-columns:minmax(180px,1fr) minmax(180px,1fr) auto;align-items:end;gap:12px;margin:12px 0 16px}.vkt-order-date-filter label{display:grid;gap:6px;min-width:0;font-size:13px;font-weight:650;color:#64203e}.vkt-order-date-filter input{box-sizing:border-box;width:100%;min-width:0;min-height:44px;padding:9px 12px;border:1px solid #ddcfbb;border-radius:10px;background:#fffefa;color:#422b39;font:inherit}.vkt-order-date-filter input:focus{outline:3px solid rgba(142,23,75,.14);border-color:#8e174b}.vkt-order-date-filter button{display:inline-flex;align-items:center;justify-content:center;gap:7px;min-height:44px;padding:0 18px;border:1px solid #8e174b;border-radius:24px;background:linear-gradient(135deg,#8e174b,#a91b5b);color:#fff;font:700 13px/1.2 Arial,sans-serif;white-space:nowrap;cursor:pointer;box-shadow:0 4px 12px rgba(142,23,75,.16);transition:transform .15s ease,box-shadow .15s ease}.vkt-order-date-filter button:hover{transform:translateY(-1px);box-shadow:0 6px 16px rgba(142,23,75,.22)}.vkt-order-date-filter button:focus-visible,.vkt-order-pagination button:focus-visible{outline:3px solid rgba(201,155,67,.45);outline-offset:2px}.vkt-order-filter-summary{font-size:12px;color:#76665a;margin:4px 0 10px}.vkt-order-pagination{display:flex;align-items:center;justify-content:center;gap:14px;margin:18px 0 4px;padding:12px;border-top:1px solid #eadfce}.vkt-order-pagination[hidden]{display:none!important}.vkt-order-pagination button{display:inline-grid;place-items:center;width:42px;height:42px;padding:0;border:1px solid #d8c4a9;border-radius:50%;background:#fffaf2;color:#8e174b;cursor:pointer;transition:background .15s ease,color .15s ease,border-color .15s ease}.vkt-order-pagination button:hover:not(:disabled){background:#8e174b;color:#fff;border-color:#8e174b}.vkt-order-pagination button:disabled{opacity:.35;cursor:not-allowed}.vkt-order-pagination button svg{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}.vkt-order-page-info{min-width:130px;text-align:center;color:#64203e;font-size:13px;font-weight:700;font-variant-numeric:tabular-nums}@media(max-width:640px){.vkt-order-date-filter{grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:9px}.vkt-order-date-filter button{grid-column:1/-1;justify-self:start;min-width:130px}.vkt-order-date-filter label{font-size:12px}.vkt-order-date-filter input{min-height:42px;padding:8px;font-size:13px}}@media(max-width:360px){.vkt-order-date-filter{grid-template-columns:1fr}.vkt-order-date-filter button{grid-column:auto}}\n</style><style>'+css+'\\n</style></head><body>'+String(data.html||'')+'<script>'+js+'<'+'/script></body></html>';
  const close=()=>overlay.remove();
  overlay.querySelector('.vkt-cms-popup-close').addEventListener('click',close);
  overlay.querySelector('.vkt-cms-popup-backdrop').addEventListener('click',close);
  const expiresAt=Date.parse(popup.popup_expires_at||'');
  if(Number.isFinite(expiresAt))window.setTimeout(close,Math.max(0,expiresAt-Date.now()));
  const escapeHandler=event=>{if(event.key==='Escape'&&document.body.contains(overlay)){close();document.removeEventListener('keydown',escapeHandler);}};
  document.addEventListener('keydown',escapeHandler);
  const style=document.createElement('style');style.id='vkt-cms-popup-style';
  style.textContent='.vkt-cms-popup-overlay{position:fixed;inset:0;z-index:1000000;display:grid;place-items:center;padding:16px;box-sizing:border-box}.vkt-cms-popup-backdrop{position:absolute;inset:0;background:rgba(30,8,20,.72);backdrop-filter:blur(3px)}.vkt-cms-popup-panel{position:relative;width:min(1240px,98vw);height:min(94dvh,1000px);max-height:94dvh;overflow:hidden;border-radius:16px;background:#fffaf2;box-shadow:0 24px 90px #16040d66}.vkt-cms-popup-panel iframe{display:block;width:100%;height:100%;min-height:0;border:0}.vkt-cms-popup-close{position:sticky;top:8px;float:right;z-index:2;margin:8px 8px -44px 0;width:36px;height:36px;border:0;border-radius:50%;background:#8e174b;color:#fff;font-size:25px;cursor:pointer}@media(max-width:600px){.vkt-cms-popup-overlay{padding:8px}.vkt-cms-popup-panel{width:100%;height:96dvh;max-height:96dvh;border-radius:12px}.vkt-cms-popup-panel iframe{height:100%;width:100%}}';
  if(!document.getElementById(style.id))document.head.append(style);
  document.body.append(overlay);
 }catch(e){/* Scheduled popup is optional and must not block storefront loading. */}
}

function bind(){
 sendVktActivity('page_view');
 window.setInterval(()=>{if(!document.hidden)sendVktActivity('heartbeat');},30000);
 document.addEventListener('visibilitychange',()=>{if(!document.hidden)sendVktActivity('heartbeat');});
 let f=$('form.search');if(f)f.addEventListener('submit',e=>{e.preventDefault();load(true);});
 let aiSearchEnabled=false;
 fetch(API+'/products/search-settings').then(r=>r.ok?r.json():null).then(cfg=>{aiSearchEnabled=Boolean(cfg?.ai_search_enabled);const help=$('#vkt-ai-search-help');if(help)help.textContent=aiSearchEnabled?'Smart search is on — matching by meaning and product keywords.':'Search by product name, fabric, colour or category.';}).catch(()=>{});
 const searchForm=$('#vkt-product-search-form'),searchInput=$('#q'),searchSubmit=$('#vkt-product-search-submit');
 if(searchInput){searchInput.disabled=false;searchInput.readOnly=false;searchInput.removeAttribute('readonly');searchInput.removeAttribute('disabled');searchInput.setAttribute('autocomplete','off');searchInput.setAttribute('inputmode','search');}
 const submitProductSearch=()=>searchForm?.requestSubmit?searchForm.requestSubmit():searchForm?.dispatchEvent(new Event('submit',{bubbles:true,cancelable:true}));
 searchSubmit?.addEventListener('click',e=>{e.preventDefault();submitProductSearch();});
 searchForm?.addEventListener('submit',async e=>{e.preventDefault();const term=String(searchInput?.value||'').trim();if(!term){searchInput?.focus();return;}const submit=searchSubmit;if(submit)submit.disabled=true;const status=$('#vkt-result-count'),help=$('#vkt-ai-search-help');window.vktAiSearchTerms='';if(status)status.textContent=aiSearchEnabled?'Finding relevant products…':'Searching products…';try{
  if(aiSearchEnabled){try{const response=await fetch(API+'/products/ai-search',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({query:term})});if(!response.ok)throw new Error('Smart search unavailable');const result=await response.json();const terms=Array.isArray(result.terms)?result.terms.filter(x=>typeof x==='string'&&x.trim()).slice(0,8):[];window.vktAiSearchTerms=[term,...terms].join(',');if(result.category){const category=$('#vkt-filter-category');if(category){const match=[...category.options].find(o=>o.text.trim().toLowerCase()===String(result.category).toLowerCase());if(match)category.value=match.value;}}if(help)help.textContent='VKT smart search · '+terms.slice(0,5).join(', ');}catch(_){window.vktAiSearchTerms='';if(help)help.textContent='Smart matching is temporarily unavailable; showing keyword matches.';}}
  window.vktCategory='';if(!window.vktAiSearchTerms){const category=$('#vkt-filter-category');if(category)category.value='';}await load(true);
 }finally{if(submit)submit.disabled=false;}});
 searchInput?.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();submitProductSearch();}});
 searchInput?.addEventListener('input',()=>{if(searchSubmit)searchSubmit.disabled=false;});

 $('#vkt-apply-filters')?.addEventListener('click',()=>{if(!confirmStoreAction('Apply the selected product filters?'))return;window.vktCategory='';load(true);note('Product filters applied.');});
 $('#vkt-clear-filters')?.addEventListener('click',()=>{if(!confirmStoreAction('Clear all product filters and show the full catalogue?'))return;['#vkt-filter-category','#vkt-min-price','#vkt-max-price'].forEach(s=>{const x=$(s);if(x)x.value='';});$('#vkt-sort').value='newest';window.vktCategory='';if($('#q'))$('#q').value='';load(true);});
 ['#vkt-filter-category','#vkt-sort'].forEach(s=>$(s)?.addEventListener('change',()=>{window.vktCategory='';load(true);}));
 ['#vkt-min-price','#vkt-max-price'].forEach(s=>$(s)?.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();load(true);}}));
 // Capture account/cart actions before legacy inline handlers so all entry points
 // consistently open the live sign-in, OTP registration and cart workflows.
 document.addEventListener('click',e=>{
  const target=e.target instanceof Element?e.target:null;
   const trigger=target?.closest('.signin-tool, .wishlist-tool, .cart-tool, [onclick*="showModal"]');
  if(!trigger)return;
  const inline=trigger.getAttribute('onclick')||'';
  const isCart=trigger.classList.contains('cart-tool')||inline.includes("'cart'")||inline.includes('"cart"');
  const isWishlist=trigger.classList.contains('wishlist-tool');
  const isAccount=trigger.classList.contains('signin-tool')||inline.includes("'account'")||inline.includes('"account"');
  if(isCart){e.preventDefault();e.stopImmediatePropagation();showCart();}
  else if(isWishlist){e.preventDefault();e.stopImmediatePropagation();openWishlist();}
  else if(isAccount){e.preventDefault();e.stopImmediatePropagation();if(!token){showModal('account');login();}else openAccount();}
 },true);
 $$('#shop .product').forEach(p=>p.remove());
 Promise.allSettled([loadCategories(),load(),renderPublishedCMSSections()]);
 restoreStorefrontSession();
}
let st=document.createElement('style');
st.textContent='.vkt-spinner{display:inline-block;width:15px;height:15px;border:2px solid currentColor;border-right-color:transparent;border-radius:50%;vertical-align:-3px;margin-right:8px;animation:vkt-spin .7s linear infinite}@keyframes vkt-spin{to{transform:rotate(360deg)}}.vkt-add,.vkt-wish{margin:8px 6px 0 0;padding:9px 14px;border:1px solid #8e174b;border-radius:20px;background:#8e174b;color:white;cursor:pointer}.vkt-add:disabled{opacity:.5;cursor:not-allowed}.vkt-wish{background:transparent;color:#8e174b}#shop .product>img{width:100%;height:250px;object-fit:cover}#shop .product strong{display:block;color:#8e174b;margin-top:8px}#shop .product .vkt-pricing-options{display:none!important}#shop .product .vkt-product-actions{display:flex!important;flex-flow:row wrap!important;align-items:center;justify-content:space-between;gap:8px;width:100%;min-width:0}#shop .product .vkt-product-actions .vkt-add{box-sizing:border-box;display:inline-flex;align-items:center;justify-content:center;flex:1 0 max-content!important;width:auto!important;min-width:max-content!important;max-width:100%;min-height:44px;padding:12px 16px;border-radius:28px;line-height:1.2;font-size:15px;font-weight:700;text-align:center;white-space:nowrap!important;word-break:normal!important;overflow-wrap:normal!important;hyphens:none}#shop .product .vkt-product-actions .vkt-wish{box-sizing:border-box;flex:0 0 58px;width:58px;height:58px;min-width:58px;min-height:58px;padding:0;margin:0;border:1.5px solid #d8cbbb;border-radius:50%;display:inline-flex;align-items:center;justify-content:center;line-height:1;font-size:30px;background:#fffdf8;color:#8e174b;aspect-ratio:1/1}#shop .product .vkt-product-actions .vkt-wish:focus-visible{outline:3px solid #c99b43;outline-offset:2px}.vkt-variant-label{display:block;margin:8px 0}.vkt-variant{display:block;width:100%;padding:8px;margin-top:4px}#vkt-address label,#vkt-cod label{display:block;margin:10px 0}#vkt-address input,#vkt-cod select,#vkt-cod textarea{display:block;max-width:100%;width:100%;padding:9px}';
st.textContent += ".vkt-detail-actions{display:flex;flex-wrap:wrap;align-items:stretch;gap:12px;width:100%}.vkt-detail-actions>button,.vkt-tryon{box-sizing:border-box;display:inline-flex;align-items:center;justify-content:center;min-height:56px;height:56px;padding:12px 20px;line-height:1.2;white-space:nowrap;flex:1 1 calc(50% - 6px);min-width:0;border-radius:32px;font:inherit;font-weight:700}.vkt-detail-actions .vkt-add{background:#a00050;color:#fff;border:1px solid #a00050}.vkt-detail-actions .vkt-buy-now{background:#f2b832;color:#482b12;border:1px solid #c99b43}.vkt-detail-actions .vkt-wish{flex-basis:100%;width:100%;background:transparent;color:#8e174b;border:1px solid #8e174b}.vkt-tryon{width:100%;flex:1 0 100%;margin-top:12px;background:#fff8ec;color:#8e174b;border:1px solid #c99b43}.vkt-detail-actions>button:disabled,.vkt-tryon:disabled{opacity:.5;cursor:not-allowed}@media(max-width:480px){.vkt-detail-actions{gap:10px}.vkt-detail-actions>button,.vkt-tryon{min-height:56px;height:56px;padding:10px 12px;font-size:clamp(14px,4vw,17px)}}";
st.textContent += ".vkt-wish{box-sizing:border-box!important;width:44px!important;height:44px!important;min-width:44px!important;min-height:44px!important;padding:0!important;margin:8px 6px 0 0!important;display:inline-flex!important;align-items:center!important;justify-content:center!important;line-height:1!important;font-size:25px!important;text-align:center!important;flex:0 0 44px!important;border-radius:50%!important}.vkt-wish::first-letter{line-height:1}.vkt-detail-actions .vkt-wish{width:100%!important;height:44px!important;min-height:44px!important;flex:1 1 100%!important;border-radius:24px!important;padding:0 16px!important;font-size:16px!important}.vkt-account-wishlist-actions .vkt-wish{width:44px!important;height:44px!important;min-height:44px!important}.vkt-wish svg,.vkt-wish i{width:22px;height:22px;display:block;flex:none}";
st.textContent += ".vkt-order-card{align-items:center}.vkt-order-side{display:flex;flex-direction:column;align-items:flex-end;gap:7px}.vkt-order-details,.vkt-back-orders{border:1px solid #8e174b;background:#fff8ef;color:#76163f;border-radius:18px;padding:7px 12px;cursor:pointer;font-weight:700}.vkt-order-detail-head{display:flex;justify-content:space-between;gap:12px;align-items:center}.vkt-order-meta{color:#75675f;font-size:13px}.vkt-order-timeline{display:flex;justify-content:space-between;gap:5px;margin:18px 0 24px}.vkt-track-step{flex:1;display:flex;flex-direction:column;align-items:center;gap:7px;text-align:center;color:#8c8179}.vkt-track-step span{width:13px;height:13px;border-radius:50%;border:2px solid #cdbba8;background:#fff}.vkt-track-step.done{color:#72183e;font-weight:700}.vkt-track-step.done span{background:#a21d58;border-color:#a21d58}.vkt-track-step small{font-size:11px}.vkt-order-totals{background:#fff8ef;border-radius:12px;padding:10px 14px}.vkt-order-totals p{display:flex;justify-content:space-between;gap:12px}.vkt-order-alert{padding:12px;background:#fff2e8;border-radius:10px;color:#8b3b20}@media(max-width:520px){.vkt-order-timeline{flex-wrap:wrap}.vkt-track-step{min-width:18%}.vkt-order-card{align-items:flex-start}.vkt-order-side{min-width:90px}}\n";
st.textContent += "\\n/* Checkout order summary and quantity controls */\\n.vkt-checkout-items{margin:12px 0 16px;padding:14px;border:1px solid #eadcc8;border-radius:14px;background:#fffaf2}.vkt-checkout-items>h3{margin:0 0 10px;color:#702342}.vkt-checkout-item{display:grid;grid-template-columns:58px minmax(0,1fr) auto;align-items:center;gap:12px;padding:9px 0;border-bottom:1px solid #eee2d3}.vkt-checkout-item img,.vkt-checkout-item-image{width:58px;height:68px;object-fit:cover;border-radius:8px;background:#f2e7d7;display:grid;place-items:center}.vkt-checkout-item-copy{display:grid;gap:4px;min-width:0}.vkt-checkout-item-copy small{color:#78695e;font-size:11px}.vkt-checkout-quantity{display:flex;align-items:center;gap:6px}.vkt-checkout-quantity button{width:28px;height:28px;border:1px solid #d8c4a9;border-radius:50%;background:#fff;color:#7a1745;font-weight:700}.vkt-checkout-quantity input{width:48px;height:28px;text-align:center;border:1px solid #d8c4a9;border-radius:7px}.vkt-checkout-items-total{text-align:right;font-weight:700;color:#702342;margin:12px 0 0}@media(max-width:520px){.vkt-checkout-item{grid-template-columns:48px minmax(0,1fr);}.vkt-checkout-item img,.vkt-checkout-item-image{width:48px;height:58px}.vkt-checkout-item>b{grid-column:2;text-align:right}}\\n";
st.textContent += "\n/* Back-in-stock subscription form */\n.vkt-back-stock-form{margin-top:18px;padding:15px;border:1px solid #eadfce;border-radius:13px;background:#fff8ef}.vkt-back-stock-form h4{margin:0 0 6px;color:#702342}.vkt-back-stock-form p{font-size:13px;color:#75675f}.vkt-back-stock-form label{display:block;margin:10px 0;color:#59213c;font-weight:650}.vkt-back-stock-form input,.vkt-back-stock-form select{display:block;box-sizing:border-box;width:100%;padding:10px;border:1px solid #d9c8b5;border-radius:8px;background:#fff;margin-top:5px;font:inherit}.vkt-back-stock-submit{border:0;border-radius:22px;background:#8e174b;color:#fff;padding:10px 18px;font-weight:700;cursor:pointer}.vkt-back-stock-submit:disabled{opacity:.6}.vkt-back-stock-message{display:block;margin-top:8px;color:#702342;font-size:13px}\n";
st.textContent += "\n/* VKT checkout coupon entry */\n.vkt-coupon-box{margin:16px 0;padding:14px;border:1px solid #e8d8c4;border-radius:12px;background:#fffaf3}.vkt-coupon-box>label{display:block;font-weight:700;color:#702342;margin-bottom:8px}.vkt-coupon-row{display:flex;gap:8px}.vkt-coupon-row input{min-width:0;flex:1;padding:11px;border:1px solid #d9c8b5;border-radius:8px;font:inherit;text-transform:uppercase}.vkt-coupon-row button{border:0;border-radius:8px;background:#8e174b;color:#fff;padding:10px 16px;font-weight:700}.vkt-coupon-row button:disabled{opacity:.6}.vkt-coupon-box p{margin:8px 0 0;font-size:13px;color:#702342;overflow-wrap:anywhere}\n";
st.textContent += "\n/* VKT checkout payment choices */\n#vkt-new-address-wrap[hidden]{display:none!important}.vkt-payment-choice{border:1px solid #dfcfb8;border-radius:12px;padding:12px;margin:16px 0;background:#fffaf1}.vkt-payment-choice legend{font-weight:700;color:#102b55;padding:0 6px}.vkt-payment-choice label{display:flex!important;align-items:center;gap:9px;margin:9px 0!important}.vkt-payment-choice input{width:auto!important;max-width:none!important;display:inline-block!important;accent-color:#8e174b}.vkt-payment-choice label:first-of-type{font-weight:600;color:#8e174b}\n";
st.textContent += "\n.vkt-account-head{padding:18px;border-radius:16px;background:linear-gradient(120deg,#6f173d,#a91b5b);color:#fff;margin:12px 0}.vkt-account-head span{font-size:11px;letter-spacing:2px}.vkt-account-head h2{margin:7px 0}.vkt-account-head p{margin:0;color:#fff}.vkt-account-nav{display:flex;gap:8px;overflow:auto;margin:14px 0}.vkt-account-nav button{border:1px solid #d9c8b5;background:#fff8ef;border-radius:20px;padding:9px 14px;white-space:nowrap;color:#55203a}.vkt-account-nav button.active{background:#70183e;color:#fff}.vkt-account-section h3{color:#59213c}.vkt-account-card{display:flex;justify-content:space-between;gap:12px;align-items:center;padding:12px;margin:8px 0;border:1px solid #eadfce;border-radius:12px;background:#fff}.vkt-account-card small{display:block;margin-top:5px;color:#766b64}.vkt-account-empty{padding:16px;background:#fff8ef;border-radius:10px}.vkt-saved-address-choice,.vkt-new-address-fields{padding:12px;border:1px solid #eadfce;border-radius:12px;background:#fffaf2;margin:12px 0}.vkt-new-address-fields label{display:block;margin:10px 0}.vkt-new-address-fields input,.vkt-saved-address-choice select{display:block;width:100%;box-sizing:border-box;padding:10px;border:1px solid #d8c8b7;border-radius:8px}.vkt-save-address-choice{display:flex!important;align-items:center;gap:8px}.vkt-save-address-choice input{width:auto}.vkt-add-new-address,.vkt-cancel-new-address{border:1px solid #8e174b;border-radius:18px;background:#fff8ef;color:#8e174b;padding:9px 14px;margin:8px 0;cursor:pointer}.vkt-add-new-address:disabled{opacity:.7}.vkt-account-footer{display:flex;gap:10px;flex-wrap:wrap;margin-top:18px}\n";
st.textContent += '\n/* Account dashboard: readable tabs and safe viewport scrolling on every screen. */\n#account .modal{width:min(640px,100%);max-height:calc(100dvh - 32px);overflow-y:auto;overscroll-behavior:contain;scrollbar-gutter:stable;padding:24px 22px}#account .vkt-account-nav{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;overflow:visible;max-width:100%;padding:2px 0 8px}#account .vkt-account-nav button{min-width:0;white-space:normal;line-height:1.25;text-align:center;padding:10px 8px}#account .vkt-account-section{min-width:0}#account .vkt-account-card{min-width:0;overflow-wrap:anywhere}#account .vkt-account-footer .btn{min-width:0}#account .vkt-account-head h2{overflow-wrap:anywhere}#account .vkt-account-head p{overflow-wrap:anywhere}@media(max-width:600px){#account.modalbg{padding:10px;align-items:center}#account .modal{width:100%;max-height:calc(100dvh - 20px);padding:20px 15px;border-radius:15px}#account .vkt-account-nav{grid-template-columns:repeat(2,minmax(0,1fr));gap:7px}#account .vkt-account-nav button{font-size:13px;padding:9px 6px}#account .vkt-account-card{align-items:flex-start;flex-wrap:wrap}#account .vkt-account-footer{display:grid;grid-template-columns:1fr 1fr}#account .vkt-account-footer .btn{width:100%;padding:10px 8px;font-size:13px}}\n';
document.head.append(st);
st.textContent += `\n/* Registration form: keep submit action below fields and aligned to the start edge. */\n#account #vkt-auth{display:flex!important;flex-direction:column!important;align-items:stretch!important;gap:12px!important;width:100%!important;margin:0!important}#account #vkt-auth>label{display:flex!important;flex-direction:column!important;align-items:stretch!important;gap:6px!important;width:100%!important;margin:0!important}#account #vkt-auth>label small{display:block!important;margin-top:3px!important;line-height:1.45!important}#account #vkt-auth>button[type=submit]{display:inline-flex!important;align-self:flex-start!important;align-items:center!important;justify-content:center!important;gap:8px!important;float:none!important;clear:both!important;position:static!important;width:auto!important;min-width:190px!important;max-width:100%!important;min-height:48px!important;margin:4px 0 0!important;padding:12px 22px!important;white-space:normal!important;line-height:1.25!important;box-sizing:border-box!important}#account #vkt-auth>button[aria-busy=true]{min-width:min(260px,100%)!important}#account #vkt-auth-message{clear:both!important;margin:2px 0 0!important;min-height:1.4em!important;line-height:1.5!important}#account #vkt-auth-links{clear:both!important;margin-top:12px!important}\n.vkt-customer-dashboard{display:flex;justify-content:space-between;align-items:center;gap:18px;flex-wrap:wrap;margin:0 0 22px;padding:20px 22px;border:1px solid #e7d6bd;border-radius:16px;background:linear-gradient(115deg,#fff8ec,#f7e9df);box-shadow:0 5px 18px rgba(80,36,48,.06);scroll-margin-top:150px}.vkt-customer-dashboard-welcome span{font-size:10px;font-weight:800;letter-spacing:.16em;color:#8e174b}.vkt-customer-dashboard-welcome h2{margin:5px 0;color:#5d1938;font:600 clamp(21px,2.5vw,29px) Georgia,serif}.vkt-customer-dashboard-welcome p{margin:0;color:#6c6257;font-size:13px}.vkt-customer-dashboard-actions{display:flex;gap:8px;flex-wrap:wrap}.vkt-customer-dashboard-actions button{border:1px solid #d9c5a7;border-radius:22px;background:#fffdf8;color:#791842;padding:9px 13px;font-weight:700;cursor:pointer}.vkt-customer-dashboard-actions button:hover{background:#791842;color:#fff;border-color:#791842}@media(max-width:600px){.vkt-customer-dashboard{align-items:stretch;padding:15px;gap:13px}.vkt-customer-dashboard-actions{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}.vkt-customer-dashboard-actions button{min-width:0;padding:9px 6px;font-size:12px}}`;
st.textContent += '#vkt-auth-links{display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin-top:18px!important;font-size:16px}#vkt-auth-links a{display:inline-block!important;color:#8e174b!important;font-weight:700!important;text-decoration:underline!important;text-underline-offset:4px!important;cursor:pointer!important;padding:5px 0!important;opacity:1!important}#vkt-auth-links a:hover{color:#5f1032!important}#vkt-auth-message{display:block;min-height:1.4em;margin:12px 0;color:#5f1032}#vkt-auth input{box-sizing:border-box;max-width:100%}';
let authLinkStyle=document.createElement('style');authLinkStyle.textContent='.vkt-auth-link{appearance:none!important;border:0!important;background:transparent!important;color:#8e174b!important;padding:5px 0!important;margin:0!important;font:inherit!important;font-weight:700!important;text-decoration:underline!important;text-underline-offset:4px!important;cursor:pointer!important;pointer-events:auto!important;position:relative!important;z-index:2!important}.vkt-auth-link:hover{color:#5f1032!important}#vkt-auth-links{display:flex;gap:9px;align-items:center;flex-wrap:wrap}';document.head.append(authLinkStyle);
let tryonStyle=document.createElement('style');
tryonStyle.textContent='.vkt-tryon{display:block;width:100%;margin:8px 0 0;padding:9px 14px;border:1px solid #d5a33b;border-radius:20px;background:#fff7e9;color:#8e174b;cursor:pointer;font-weight:700}#vkt-tryon-viewer{display:none;position:fixed;inset:0;z-index:9999;background:#101827cc;align-items:center;justify-content:center;padding:16px}#vkt-tryon-viewer>div{background:#fffdf8;border-radius:16px;padding:20px;max-width:560px;width:100%;max-height:90vh;overflow:auto;text-align:center}#vkt-tryon-viewer img{display:block;max-width:100%;max-height:65vh;object-fit:contain;margin:12px auto}#vkt-tryon-viewer button{float:right;border:0;background:transparent;font-size:26px}#vkt-tryon-viewer a{display:inline-block;background:#8e174b;color:#fff;padding:10px 18px;border-radius:22px}';
document.head.append(tryonStyle);
const vktKioskStyle=document.createElement('style');
vktKioskStyle.textContent=`
#vkt-kiosk-mode{position:fixed;inset:0;z-index:10020;display:grid;place-items:center;padding:14px;background:rgba(28,12,23,.78);backdrop-filter:blur(5px);overflow:auto}
#vkt-kiosk-mode .vkt-kiosk-shell{width:min(1120px,100%);max-height:calc(100dvh - 28px);overflow-y:auto;overscroll-behavior:contain;border:1px solid #dfc59d;border-radius:20px;background:#fffdf8;color:#4c2938;box-shadow:0 24px 80px rgba(0,0,0,.32)}
#vkt-kiosk-mode .vkt-kiosk-header{display:flex;align-items:center;justify-content:space-between;gap:14px;padding:16px 20px;border-bottom:1px solid #eadbc5;background:linear-gradient(100deg,#fff8ec,#f7e9df)}
#vkt-kiosk-mode .vkt-kiosk-brand{display:flex;align-items:center;gap:13px;min-width:0}
#vkt-kiosk-mode .vkt-kiosk-brand img{width:92px;height:58px;object-fit:contain;background:#fff;border-radius:8px}
#vkt-kiosk-mode .vkt-kiosk-brand span{font-size:10px;letter-spacing:.16em;font-weight:800;color:#9a174e}
#vkt-kiosk-mode .vkt-kiosk-brand h2{margin:3px 0;color:#651a3d;font:700 23px Georgia,serif}
#vkt-kiosk-mode .vkt-kiosk-brand p{margin:0;color:#76656a;font-size:13px;overflow-wrap:anywhere}
#vkt-kiosk-mode .vkt-kiosk-close{flex:0 0 40px;width:40px;height:40px;border:1px solid #dfcdb5;border-radius:50%;background:#fff;color:#702342;font-size:25px;cursor:pointer}
#vkt-kiosk-mode .vkt-kiosk-layout{display:grid;grid-template-columns:minmax(0,1.45fr) minmax(270px,.75fr);gap:18px;padding:18px}
#vkt-kiosk-mode .vkt-kiosk-camera-panel,#vkt-kiosk-mode .vkt-kiosk-product-panel{min-width:0}
#vkt-kiosk-mode .vkt-kiosk-stage{position:relative;display:grid;place-items:center;min-height:320px;max-height:58vh;aspect-ratio:4/5;overflow:hidden;border:1px solid #d9c4a6;border-radius:15px;background:radial-gradient(circle at 50% 25%,#f7eadb,#e7d6c7)}
#vkt-kiosk-mode .vkt-kiosk-stage video,#vkt-kiosk-mode .vkt-kiosk-stage>img{width:100%;height:100%;max-height:58vh;object-fit:contain}
#vkt-kiosk-mode .vkt-kiosk-stage video{transform:scaleX(-1)}
#vkt-kiosk-mode .vkt-kiosk-stage-empty{padding:22px;color:#806d70;text-align:center;font-size:14px;line-height:1.6}
#vkt-kiosk-mode .vkt-kiosk-camera-actions{display:flex;flex-wrap:wrap;gap:9px;margin-top:12px}
#vkt-kiosk-mode .vkt-kiosk-secondary,#vkt-kiosk-mode .vkt-kiosk-upload{display:inline-flex;align-items:center;justify-content:center;min-height:42px;padding:9px 15px;border:1px solid #d9c4a6;border-radius:22px;background:#fff8ee;color:#702342;font-weight:700;font-size:13px;cursor:pointer}
#vkt-kiosk-mode button:disabled{opacity:.5;cursor:not-allowed}
#vkt-kiosk-mode .vkt-kiosk-status{min-height:24px;margin:12px 0 0;color:#6c4b5b;font-size:13px;line-height:1.5}
#vkt-kiosk-mode .vkt-kiosk-status.is-error{color:#b42318}
#vkt-kiosk-mode .vkt-kiosk-product-panel{padding:15px;border:1px solid #eadbc5;border-radius:15px;background:#fffaf2}
#vkt-kiosk-mode .vkt-kiosk-product-preview{display:grid;place-items:center;height:170px;margin-bottom:12px;border-radius:11px;background:#f5eadc;overflow:hidden}
#vkt-kiosk-mode .vkt-kiosk-product-preview img{width:100%;height:100%;object-fit:contain}
#vkt-kiosk-mode .vkt-kiosk-product-panel h3{margin:7px 0;color:#5f193a;font:700 19px Georgia,serif}
#vkt-kiosk-mode .vkt-kiosk-price{margin:0 0 12px;color:#9a174e;font-weight:800}
#vkt-kiosk-mode .vkt-kiosk-field{display:grid;gap:6px;margin:12px 0;color:#624050;font-size:13px;font-weight:700}
#vkt-kiosk-mode .vkt-kiosk-field select{width:100%;min-height:44px;padding:9px 12px;border:1px solid #d9c4a6;border-radius:9px;background:#fff;color:#4c2938;font:inherit}
#vkt-kiosk-mode .vkt-kiosk-consent{display:flex;align-items:flex-start;gap:9px;margin:15px 0;color:#66555b;font-size:12px;line-height:1.5}
#vkt-kiosk-mode .vkt-kiosk-consent input{width:18px;height:18px;flex:0 0 auto;margin:0;accent-color:#8e174b}
#vkt-kiosk-mode .vkt-kiosk-submit,#vkt-kiosk-mode .vkt-kiosk-history{display:flex;justify-content:center;align-items:center;width:100%;min-height:46px;margin-top:9px;padding:11px 15px;border:0;border-radius:24px;background:linear-gradient(100deg,#8e174b,#b52b65);color:#fff;font-weight:800;cursor:pointer}
#vkt-kiosk-mode .vkt-kiosk-history{border:1px solid #d8c4a7;background:#fff;color:#702342}
#vkt-kiosk-mode .vkt-kiosk-privacy{margin:12px 0 0;color:#84777a;font-size:11px;line-height:1.5}
@media(max-width:760px){#vkt-kiosk-mode{padding:6px;align-items:start}#vkt-kiosk-mode .vkt-kiosk-shell{max-height:calc(100dvh - 12px);border-radius:14px}#vkt-kiosk-mode .vkt-kiosk-header{padding:12px}#vkt-kiosk-mode .vkt-kiosk-brand img{width:70px;height:46px}#vkt-kiosk-mode .vkt-kiosk-brand h2{font-size:19px}#vkt-kiosk-mode .vkt-kiosk-layout{grid-template-columns:1fr;gap:12px;padding:12px}#vkt-kiosk-mode .vkt-kiosk-stage{min-height:230px;max-height:42vh;aspect-ratio:4/3}#vkt-kiosk-mode .vkt-kiosk-stage video,#vkt-kiosk-mode .vkt-kiosk-stage>img{max-height:42vh}#vkt-kiosk-mode .vkt-kiosk-camera-actions{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}#vkt-kiosk-mode .vkt-kiosk-secondary,#vkt-kiosk-mode .vkt-kiosk-upload{min-width:0;width:100%;box-sizing:border-box;padding:9px 7px;font-size:12px}#vkt-kiosk-mode .vkt-kiosk-product-preview{height:130px}}
@media(max-width:380px){#vkt-kiosk-mode .vkt-kiosk-brand img{width:56px;height:40px}#vkt-kiosk-mode .vkt-kiosk-camera-actions{grid-template-columns:1fr 1fr}#vkt-kiosk-mode .vkt-kiosk-secondary,#vkt-kiosk-mode .vkt-kiosk-upload{font-size:11px}}
`;
vktKioskStyle.textContent+=`
#vkt-kiosk-mode .vkt-kiosk-dashboard{margin-left:auto;margin-right:8px;border:1px solid #8e174b;border-radius:18px;padding:8px 13px;background:#fff;color:#8e174b;font-weight:700;cursor:pointer;white-space:nowrap}
#vkt-kiosk-mode .vkt-kiosk-dashboard:hover{background:#8e174b;color:#fff}
#vkt-kiosk-mode .vkt-generated-qr-wrap{position:absolute;right:12px;bottom:12px;z-index:12;display:flex;flex-direction:column;align-items:center;gap:3px;padding:5px 6px 4px;border-radius:8px;background:#fff;box-shadow:0 2px 12px #0004;text-decoration:none;color:#541b39;font:600 9px/1.15 Arial,sans-serif}
#vkt-kiosk-mode .vkt-generated-qr-wrap img{display:block;width:76px;height:76px;object-fit:contain}
#vkt-kiosk-mode .vkt-generated-qr-wrap[hidden]{display:none!important}
#vkt-kiosk-mode .vkt-stage-tip{display:none!important}
@media(max-width:600px){#vkt-kiosk-mode .vkt-generated-qr-wrap{right:7px;bottom:7px}#vkt-kiosk-mode .vkt-generated-qr-wrap img{width:62px;height:62px}#vkt-kiosk-mode .vkt-kiosk-dashboard{font-size:11px;padding:7px 9px}}
`;
document.head.append(vktKioskStyle);
const vktReferenceKioskStyle=document.createElement('style');
vktReferenceKioskStyle.textContent=`
#vkt-kiosk-mode .vkt-kiosk-workspace{width:100vw;height:100dvh;max-width:none;max-height:none;border:0;border-radius:0;background:#f0eaff;color:#241047;box-shadow:none}
#vkt-kiosk-mode .vkt-workspace-head{min-height:88px;padding:10px 3.2vw;background:linear-gradient(100deg,#3d087c,#4c0b83 55%,#33046d);border:0;color:#fff}
#vkt-kiosk-mode .vkt-kiosk-brandline{display:flex;align-items:center;gap:16px;width:100%;color:#fff;font-size:clamp(18px,2.8vw,36px);font-weight:800}
#vkt-kiosk-mode .vkt-kiosk-brandline img{width:clamp(130px,23vw,330px);height:60px;object-fit:contain;object-position:left center}
#vkt-kiosk-mode .vkt-kiosk-divider{height:42px;width:1px;background:#ffffff35;margin:0 12px}
#vkt-kiosk-mode .vkt-kiosk-titleline{font-size:clamp(19px,3vw,38px);font-weight:750;white-space:nowrap}
#vkt-kiosk-mode .vkt-kiosk-close{background:#ffffff20;color:#fff;border:1px solid #ffffff55}
#vkt-kiosk-mode .vkt-workspace-body{display:block;height:calc(100dvh - 88px);overflow:hidden;background:linear-gradient(135deg,#e7d7fa,#f7f1ff)}
#vkt-kiosk-mode .vkt-product-drawer{position:absolute;z-index:10;inset:10px auto 100px 10px;width:min(340px,85vw);border:1px solid #d8c6f2;border-radius:18px;box-shadow:0 12px 35px #30105a35}
#vkt-kiosk-mode .vkt-product-drawer.is-collapsed{display:none}
#vkt-kiosk-mode .vkt-live-main{height:100%;width:100%;padding:10px 1.2vw 14px;gap:10px;background:transparent}
#vkt-kiosk-mode .vkt-live-toolbar{display:none}
#vkt-kiosk-mode .vkt-live-stage{flex:1;min-height:0;width:100%;border:7px solid #fff;border-radius:28px;background:linear-gradient(135deg,#d9c3ac,#f4e6d4);box-shadow:0 0 0 2px #c6a8ec;position:relative}
#vkt-kiosk-mode .vkt-live-stage video,#vkt-kiosk-mode .vkt-live-stage>img{object-fit:cover}
#vkt-kiosk-mode .vkt-stage-tip{background:#4d087d;color:#fff}
#vkt-kiosk-mode .vkt-capture-strip{display:none!important}
#vkt-kiosk-mode .vkt-live-actions{min-height:104px;flex-wrap:nowrap;justify-content:space-between;padding:10px 14px;border:5px solid #fff;border-radius:26px;background:#f5efff;box-shadow:0 0 0 2px #d6c0f3}
#vkt-kiosk-mode .vkt-camera-switch,#vkt-kiosk-mode #vkt-toggle-drawer,#vkt-kiosk-mode #vkt-generate{min-height:64px;border-radius:40px;padding:12px 24px;font-size:clamp(13px,1.5vw,20px);font-weight:800;box-shadow:0 5px 10px #4b167d25}
#vkt-kiosk-mode #vkt-toggle-drawer{display:inline-flex!important;background:linear-gradient(110deg,#8500c9,#4c05a4);color:#fff}
#vkt-kiosk-mode #vkt-camera-switch{background:#fff;color:#4b1687;border:1px solid #d8c5ef}
#vkt-kiosk-mode #vkt-camera-reconnect{display:none}
#vkt-kiosk-mode .vkt-camera-consent{max-width:180px;font-size:11px;color:#4d2678}
#vkt-kiosk-mode #vkt-generate{background:linear-gradient(110deg,#b700c9,#6300a8);color:#fff}
#vkt-kiosk-mode .vkt-kiosk-status{font-size:12px;color:#4e2b78;margin:0}
#vkt-kiosk-mode .vkt-kiosk-credit{margin:0;text-align:center;font-size:8px;line-height:1.2;letter-spacing:.2px;color:#826b9d;opacity:.9}
#vkt-kiosk-mode .vkt-live-stage{isolation:isolate;overflow:hidden}#vkt-kiosk-mode #vkt-kiosk-countdown{position:absolute!important;inset:0!important;z-index:9999!important;display:grid!important;place-items:center!important;visibility:visible!important;opacity:1!important;background:#24113a99!important;color:#fff!important;font-size:clamp(96px,24vw,260px)!important;line-height:1!important;font-weight:900!important;text-shadow:0 4px 28px #210638!important;pointer-events:none!important;border-radius:inherit}
#vkt-kiosk-mode .vkt-live-stage #vkt-live-preview{position:absolute;inset:0;width:100%;height:100%;max-width:none;max-height:none;object-fit:contain;z-index:4;background:#24113a}
#vkt-kiosk-mode .vkt-kiosk-processing{position:absolute;inset:0;z-index:5;display:grid;place-items:center;overflow:hidden;background:#24113a}
#vkt-kiosk-mode .vkt-kiosk-processing[hidden]{display:none}
#vkt-kiosk-mode .vkt-kiosk-processing>img{width:100%;height:100%;object-fit:contain;filter:saturate(.96)}
#vkt-kiosk-mode .vkt-kiosk-processing>img.vkt-kiosk-source-image{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;filter:none;z-index:1;background:#24113a}
#vkt-kiosk-mode .vkt-kiosk-scanline{z-index:3;pointer-events:none}
#vkt-kiosk-mode .vkt-kiosk-scanline-vertical{position:absolute;top:0;bottom:0;left:0;width:3px;z-index:3;pointer-events:none;background:linear-gradient(180deg,transparent 0%,#f6dcff 20%,#fff 50%,#f6dcff 80%,transparent 100%);box-shadow:0 0 14px 4px #d66aff;animation:vktKioskScanVertical 2.8s ease-in-out infinite}
#vkt-kiosk-mode .vkt-kiosk-scan-glow{z-index:2}
#vkt-kiosk-mode .vkt-kiosk-stars{position:absolute;inset:0;z-index:4;pointer-events:none;overflow:hidden}
#vkt-kiosk-mode .vkt-kiosk-stars i{position:absolute;left:var(--star-x);top:var(--star-y);width:5px;height:5px;border-radius:50%;background:#fff8cf;box-shadow:0 0 8px 3px #f4c8ff;opacity:0;animation:vktKioskStar 2.6s ease-in-out var(--star-delay) infinite}
#vkt-kiosk-mode .vkt-kiosk-processing-label{z-index:5}
@keyframes vktKioskScanVertical{0%{left:0;opacity:.35}8%{opacity:1}92%{opacity:1}100%{left:100%;opacity:.35}}
@keyframes vktKioskStar{0%,100%{opacity:0;transform:scale(.35) rotate(0)}35%,65%{opacity:1;transform:scale(1.25) rotate(45deg)}}
@media(prefers-reduced-motion:reduce){#vkt-kiosk-mode .vkt-kiosk-scanline-vertical,#vkt-kiosk-mode .vkt-kiosk-stars i{animation:none;opacity:.45}}
#vkt-kiosk-mode .vkt-kiosk-scanline{position:absolute;left:0;right:0;top:0;height:3px;background:linear-gradient(90deg,transparent,#f6dcff 20%,#fff 50%,#f6dcff 80%,transparent);box-shadow:0 0 14px 4px #d66aff;animation:vktKioskScan 2.4s ease-in-out infinite}
#vkt-kiosk-mode .vkt-kiosk-scan-glow{position:absolute;inset:0;background:linear-gradient(180deg,transparent 0%,#bd68ff24 48%,transparent 100%);background-size:100% 38%;background-repeat:no-repeat;animation:vktKioskGlow 2.4s linear infinite;pointer-events:none}
#vkt-kiosk-mode .vkt-kiosk-processing-label{position:absolute;left:50%;bottom:18px;transform:translateX(-50%);padding:8px 15px;border-radius:24px;background:#4b087dcc;color:#fff;font-size:clamp(10px,1.2vw,14px);font-weight:700;white-space:nowrap;box-shadow:0 3px 14px #210b3a55}
@keyframes vktKioskScan{0%{top:0;opacity:.35}8%{opacity:1}92%{opacity:1}100%{top:100%;opacity:.35}}
@keyframes vktKioskGlow{0%{background-position:0 -40%}100%{background-position:0 140%}}
@media(prefers-reduced-motion:reduce){#vkt-kiosk-mode .vkt-kiosk-scanline,#vkt-kiosk-mode .vkt-kiosk-scan-glow{animation:none}}
#vkt-kiosk-mode .vkt-workspace-foot{display:none}
#vkt-kiosk-mode #vkt-capture-person{display:inline-flex!important;position:fixed;left:-9999px}
#vkt-kiosk-mode #vkt-person-upload{display:none}
#vkt-kiosk-mode .vkt-upload-photo{min-height:64px;border:1px solid #d8c5ef;border-radius:40px;padding:12px 20px;background:#fff;color:#4b1687;font-weight:800;cursor:pointer}
 #vkt-kiosk-mode .vkt-generated-result{position:absolute;inset:8px 8px 124px;z-index:4;background:#d8c6e9;border:7px solid #fff;border-radius:25px}
#vkt-kiosk-mode .vkt-generated-result img{max-height:calc(100dvh - 250px);max-width:100%;height:100%;width:auto;object-fit:contain}
#vkt-kiosk-mode .vkt-result-qr{position:absolute;right:24px;bottom:24px;width:220px;padding:12px;border:5px solid #fff;border-radius:22px;background:#fff;color:#35106c;text-align:center;box-shadow:0 8px 28px #210b3a40}
#vkt-kiosk-mode .vkt-result-qr img{display:block;width:150px;height:150px;margin:0 auto 8px;object-fit:contain}
#vkt-kiosk-mode .vkt-result-qr strong{font-size:16px;line-height:1.3}
@media(max-width:700px){#vkt-kiosk-mode .vkt-workspace-head{min-height:64px;padding:8px 12px}#vkt-kiosk-mode .vkt-kiosk-brandline{gap:7px;font-size:16px}#vkt-kiosk-mode .vkt-kiosk-brandline img{width:92px;height:42px}#vkt-kiosk-mode .vkt-kiosk-divider{margin:0 3px;height:30px}#vkt-kiosk-mode .vkt-kiosk-titleline{font-size:16px;white-space:normal}#vkt-kiosk-mode .vkt-workspace-body{height:calc(100dvh - 64px)}#vkt-kiosk-mode .vkt-live-main{padding:6px;gap:7px}#vkt-kiosk-mode .vkt-live-stage{border-width:4px;border-radius:18px}#vkt-kiosk-mode .vkt-live-actions{min-height:76px;padding:6px;gap:5px;border-width:3px;border-radius:18px}#vkt-kiosk-mode .vkt-camera-switch,#vkt-kiosk-mode #vkt-toggle-drawer,#vkt-kiosk-mode #vkt-generate{min-height:48px;padding:8px 10px;font-size:11px;white-space:normal}#vkt-kiosk-mode .vkt-camera-consent{max-width:82px;font-size:9px}#vkt-kiosk-mode .vkt-result-qr{right:8px;bottom:8px;width:118px;padding:6px;border-width:3px;border-radius:12px}#vkt-kiosk-mode .vkt-result-qr img{width:76px;height:76px;margin-bottom:3px}#vkt-kiosk-mode .vkt-result-qr strong{font-size:10px}#vkt-kiosk-mode .vkt-result-download{left:8px;bottom:54px;padding:7px 10px;font-size:10px}
#vkt-kiosk-mode .vkt-generated-result{inset:6px 6px 90px;border-width:4px;border-radius:16px}}
`;
document.head.append(vktReferenceKioskStyle);
const vktKioskResponsiveStyle=document.createElement('style');
vktKioskResponsiveStyle.textContent=`
/* Full-viewport camera stage and device-aware kiosk controls */
#vkt-kiosk-mode,#vkt-kiosk-mode .vkt-kiosk-workspace{position:fixed!important;inset:0!important;width:100vw!important;height:100vh!important;height:100dvh!important;max-width:none!important;max-height:none!important;margin:0!important}
#vkt-kiosk-mode .vkt-workspace-head{flex:0 0 auto;min-height:clamp(54px,8vh,84px);padding:clamp(6px,1.4vh,12px) clamp(10px,2vw,28px)}
#vkt-kiosk-mode .vkt-workspace-body{height:calc(100dvh - clamp(54px,8vh,84px))!important;min-height:0!important;display:flex!important;overflow:hidden!important}
#vkt-kiosk-mode .vkt-live-main{display:flex!important;flex-direction:column!important;flex:1 1 auto!important;min-width:0!important;min-height:0!important;height:100%!important;padding:clamp(4px,1vw,12px)!important;gap:clamp(5px,1vh,10px)!important}
#vkt-kiosk-mode .vkt-live-stage{flex:1 1 0!important;min-height:0!important;min-width:0!important;width:100%!important;height:100%!important;overflow:hidden!important;display:flex!important;align-items:center!important;justify-content:center!important}
#vkt-kiosk-mode .vkt-live-stage video,#vkt-kiosk-mode .vkt-live-stage>img{display:block!important;width:100%!important;height:100%!important;max-width:100%!important;max-height:100%!important;object-fit:contain!important}
#vkt-kiosk-mode .vkt-live-empty{inset:0!important}
#vkt-kiosk-mode .vkt-live-actions{display:grid!important;grid-template-columns:repeat(auto-fit,minmax(min(100%,116px),1fr))!important;align-items:center!important;justify-items:stretch!important;flex:0 0 auto!important;width:100%!important;min-height:clamp(64px,12vh,108px)!important;padding:clamp(5px,1vw,12px)!important;gap:clamp(5px,1vw,12px)!important;overflow:visible!important}
#vkt-kiosk-mode .vkt-live-actions>button,#vkt-kiosk-mode .vkt-live-actions>label,#vkt-kiosk-mode .vkt-live-actions>select{box-sizing:border-box!important;width:100%!important;min-width:0!important;min-height:clamp(42px,7vh,68px)!important;margin:0!important;padding:clamp(5px,1vw,12px)!important;display:flex!important;align-items:center!important;justify-content:center!important;gap:6px!important;text-align:center!important;white-space:normal!important;font-size:clamp(11px,1.15vw,17px)!important;line-height:1.2!important}
#vkt-kiosk-mode .vkt-live-actions .vkt-camera-consent{font-size:clamp(9px,.9vw,13px)!important}
#vkt-kiosk-mode .vkt-live-actions .vkt-camera-consent input{flex:0 0 auto}
#vkt-kiosk-mode #vkt-person-upload{display:none!important}
#vkt-kiosk-mode .vkt-kiosk-status{flex:0 0 auto;min-height:1em;margin:0!important;font-size:clamp(10px,.9vw,13px)}
#vkt-kiosk-mode .vkt-product-drawer{max-height:calc(100dvh - 100px)!important}
@media(max-width:700px){
 #vkt-kiosk-mode .vkt-workspace-head{min-height:54px;padding:5px 9px}
 #vkt-kiosk-mode .vkt-workspace-body{height:calc(100dvh - 54px)!important}
 #vkt-kiosk-mode .vkt-kiosk-brandline img{width:clamp(72px,19vw,112px);height:38px}
 #vkt-kiosk-mode .vkt-kiosk-titleline{font-size:clamp(13px,3.4vw,18px)}
 #vkt-kiosk-mode .vkt-live-main{padding:4px!important;gap:5px!important}
 #vkt-kiosk-mode .vkt-live-stage{border-width:3px!important;border-radius:12px!important}
 #vkt-kiosk-mode .vkt-live-actions{grid-template-columns:repeat(auto-fit,minmax(82px,1fr))!important;min-height:0!important;padding:5px!important;gap:5px!important;border-width:2px!important;border-radius:14px!important}
 #vkt-kiosk-mode .vkt-live-actions>button,#vkt-kiosk-mode .vkt-live-actions>label,#vkt-kiosk-mode .vkt-live-actions>select{min-height:42px!important;padding:5px!important;font-size:10px!important;border-radius:12px!important}
 #vkt-kiosk-mode .vkt-live-actions .vkt-camera-consent{font-size:9px!important}
 #vkt-kiosk-mode .vkt-stage-tip{max-width:80%;font-size:10px}
}
@media(orientation:landscape) and (max-height:520px){
 #vkt-kiosk-mode .vkt-workspace-head{min-height:44px;padding:3px 10px}
 #vkt-kiosk-mode .vkt-workspace-body{height:calc(100dvh - 44px)!important}
 #vkt-kiosk-mode .vkt-live-main{padding:3px!important;gap:3px!important}
 #vkt-kiosk-mode .vkt-live-actions{grid-template-columns:repeat(auto-fit,minmax(90px,1fr))!important;min-height:48px!important;padding:3px!important;gap:4px!important}
 #vkt-kiosk-mode .vkt-live-actions>button,#vkt-kiosk-mode .vkt-live-actions>label,#vkt-kiosk-mode .vkt-live-actions>select{min-height:36px!important;font-size:10px!important}
}
`;
document.head.append(vktKioskResponsiveStyle);
const vktKioskFinalLayout=document.createElement('style');vktKioskFinalLayout.textContent=`
#vkt-kiosk-mode .vkt-workspace-head{min-height:44px!important;height:44px!important;padding:3px clamp(10px,2vw,24px)!important}
#vkt-kiosk-mode .vkt-kiosk-brandline img{height:36px!important;width:clamp(76px,12vw,150px)!important}
#vkt-kiosk-mode .vkt-camera-switch,#vkt-kiosk-mode .vkt-camera-consent,#vkt-kiosk-mode .vkt-admin-customer-fields,#vkt-kiosk-mode [id^="vkt-customer-"]{display:none!important}

#vkt-kiosk-mode #vkt-picked-variant,#vkt-kiosk-mode .vkt-upload-photo,#vkt-kiosk-mode #vkt-toggle-drawer,#vkt-kiosk-mode #vkt-person-upload{display:none!important}
#vkt-kiosk-mode #vkt-kiosk-status{display:none!important}
#vkt-kiosk-mode .vkt-generated-image-overlay{position:absolute!important;inset:0!important;width:100%!important;height:100%!important;max-width:100%!important;max-height:100%!important;object-fit:contain!important;background:#ead8c0!important;z-index:8!important}
#vkt-kiosk-mode .vkt-back-live-overlay{position:absolute!important;right:20px!important;top:20px!important;z-index:9!important;border:0!important;border-radius:999px!important;padding:14px 22px!important;background:#51008d!important;color:#fff!important;font-weight:800!important;box-shadow:0 3px 14px #0003!important;cursor:pointer!important}

#vkt-kiosk-mode .vkt-live-stage{position:relative!important;display:block!important;overflow:hidden!important}
#vkt-kiosk-mode .vkt-live-stage video,#vkt-kiosk-mode .vkt-live-stage>img{position:absolute!important;inset:0!important;width:100%!important;height:100%!important;max-width:100%!important;max-height:100%!important;object-fit:contain!important;margin:auto!important}
#vkt-kiosk-mode .vkt-live-stage video[hidden],#vkt-kiosk-mode .vkt-live-stage>img[hidden],#vkt-kiosk-mode [hidden]{display:none!important}


#vkt-kiosk-mode .vkt-kiosk-brandline{gap:10px!important;font-size:clamp(15px,2vw,25px)!important}
#vkt-kiosk-mode .vkt-kiosk-titleline{font-size:clamp(15px,2vw,25px)!important}
#vkt-kiosk-mode .vkt-workspace-body{height:calc(100dvh - 44px)!important}
#vkt-kiosk-mode #vkt-camera-switch,#vkt-kiosk-mode #vkt-camera-reconnect,#vkt-kiosk-mode .vkt-camera-consent,#vkt-kiosk-mode #vkt-capture-strip,#vkt-kiosk-mode #vkt-capture-person,#vkt-kiosk-mode #vkt-capture-garment{display:none!important}
#vkt-kiosk-mode .vkt-live-actions{grid-template-columns:repeat(auto-fit,minmax(min(100%,130px),1fr))!important}
#vkt-kiosk-mode #vkt-generate{background:linear-gradient(110deg,#a900ca,#6100a8)!important;color:#fff!important}
@media(max-width:700px){
 #vkt-kiosk-mode .vkt-workspace-head{height:38px!important;min-height:38px!important;padding:2px 7px!important}
 #vkt-kiosk-mode .vkt-workspace-body{height:calc(100dvh - 38px)!important}
 #vkt-kiosk-mode .vkt-kiosk-brandline img{height:30px!important;width:65px!important}
 #vkt-kiosk-mode .vkt-kiosk-brandline{font-size:13px!important;gap:5px!important}
 #vkt-kiosk-mode .vkt-kiosk-titleline{font-size:13px!important}
}

/* Kiosk camera-cloth flow: only Generate Try-On remains visible before generation. */
#vkt-kiosk-mode .vkt-live-toolbar,#vkt-kiosk-mode .vkt-mode-switch,#vkt-kiosk-mode .vkt-camera-consent,#vkt-kiosk-mode .vkt-camera-switch,#vkt-kiosk-mode #vkt-camera-switch,#vkt-kiosk-mode #vkt-camera-reconnect,#vkt-kiosk-mode #vkt-toggle-drawer,#vkt-kiosk-mode .vkt-upload-photo,#vkt-kiosk-mode #vkt-person-upload,#vkt-kiosk-mode #vkt-garment-upload,#vkt-kiosk-mode #vkt-capture-strip,#vkt-kiosk-mode #vkt-capture-person,#vkt-kiosk-mode #vkt-capture-garment{display:none!important}
#vkt-kiosk-mode .vkt-live-actions{display:flex!important;align-items:center!important;justify-content:center!important;flex-wrap:nowrap!important;gap:12px!important}
#vkt-kiosk-mode .vkt-live-actions>*:not(#vkt-generate):not(#vkt-back-live){display:none!important}
#vkt-kiosk-mode #vkt-generate{display:inline-flex!important;min-width:min(320px,80vw)!important;width:auto!important}
#vkt-kiosk-mode #vkt-back-live[hidden]{display:none!important}
/* Reliable scanner overlay for catalogue Try-On and Kiosk on desktop, tablet and mobile. */
#vkt-kiosk-mode .vkt-live-stage{position:relative!important;isolation:isolate!important;overflow:hidden!important}
#vkt-kiosk-mode .vkt-live-stage>.vkt-kiosk-processing{position:absolute!important;inset:0!important;z-index:10000!important;display:block!important;width:100%!important;height:100%!important;min-width:0!important;min-height:0!important;overflow:hidden!important;background:rgba(36,17,58,.94)!important;pointer-events:none!important}
#vkt-kiosk-mode .vkt-kiosk-processing[hidden]{display:none!important}
#vkt-kiosk-mode .vkt-kiosk-processing>.vkt-kiosk-source-image{position:absolute!important;inset:0!important;z-index:1!important;width:100%!important;height:100%!important;max-width:none!important;max-height:none!important;object-fit:contain!important;opacity:.72!important}
#vkt-kiosk-mode .vkt-kiosk-processing>.vkt-kiosk-scanline,#vkt-kiosk-mode .vkt-kiosk-processing>.vkt-kiosk-scanline-vertical{position:absolute!important;display:block!important;top:-35%!important;left:-12%!important;right:auto!important;bottom:auto!important;width:5px!important;height:170%!important;z-index:5!important;opacity:1!important;transform:rotate(35deg)!important;transform-origin:center!important;background:linear-gradient(180deg,transparent,#f6dcff 18%,#fff 50%,#f6dcff 82%,transparent)!important;box-shadow:0 0 18px 5px #d66aff!important;animation:vktKioskDiagonalScan .72s linear infinite!important}
#vkt-kiosk-mode .vkt-kiosk-processing>.vkt-kiosk-scanline-vertical{width:3px!important;opacity:.8!important;animation-delay:-.36s!important}
#vkt-kiosk-mode .vkt-kiosk-provider-mark{position:absolute!important;right:12px!important;bottom:10px!important;z-index:8!important;display:grid!important;place-items:center!important;width:18px!important;height:18px!important;border-radius:50%!important;background:#fff!important;color:#55113c!important;font:800 10px/1 Arial,sans-serif!important;box-shadow:0 1px 6px #0006!important;opacity:.9!important}
#vkt-kiosk-mode .vkt-kiosk-processing-label{bottom:10px!important;left:50%!important}
#vkt-kiosk-mode .vkt-kiosk-live-home{position:absolute!important;top:12px!important;left:12px!important;z-index:20!important;display:grid!important;place-items:center!important;width:42px!important;height:42px!important;padding:9px!important;border:1px solid #fff9!important;border-radius:50%!important;background:#64143fdd!important;color:#fff!important;box-shadow:0 2px 12px #0005!important;cursor:pointer!important}
#vkt-kiosk-mode .vkt-kiosk-live-home svg{display:block!important;width:22px!important;height:22px!important}
#vkt-kiosk-mode .vkt-kiosk-live-home:active{transform:scale(.94)!important}
@keyframes vktKioskDiagonalScan{0%{left:-12%;opacity:.25}8%{opacity:1}92%{opacity:1}100%{left:112%;opacity:.25}}
#vkt-kiosk-mode .vkt-kiosk-processing>.vkt-kiosk-scan-glow{position:absolute!important;display:block!important;inset:0!important;z-index:3!important;opacity:1!important;pointer-events:none!important;animation:vktKioskGlow 2.4s linear infinite!important}
#vkt-kiosk-mode .vkt-kiosk-processing>.vkt-kiosk-stars{z-index:6!important}
#vkt-kiosk-mode .vkt-kiosk-processing>.vkt-kiosk-processing-label{z-index:7!important}
@keyframes vktKioskScan{0%{top:0;opacity:.3}10%,90%{opacity:1}100%{top:calc(100% - 4px);opacity:.3}}
@keyframes vktKioskScanVertical{0%{left:0;opacity:.35}10%,90%{opacity:1}100%{left:calc(100% - 4px);opacity:.35}}
@media(max-width:900px){#vkt-kiosk-mode .vkt-live-stage>.vkt-kiosk-processing{inset:0!important}#vkt-kiosk-mode .vkt-kiosk-processing>.vkt-kiosk-scanline{height:3px!important}#vkt-kiosk-mode .vkt-kiosk-processing>.vkt-kiosk-scanline-vertical{width:3px!important}}
@media(prefers-reduced-motion:reduce){#vkt-kiosk-mode .vkt-kiosk-processing>.vkt-kiosk-scanline,#vkt-kiosk-mode .vkt-kiosk-processing>.vkt-kiosk-scanline-vertical,#vkt-kiosk-mode .vkt-kiosk-processing>.vkt-kiosk-scan-glow{animation-duration:8s!important}}

`;document.head.append(vktKioskFinalLayout);

/* Customer-facing kiosk: use the available viewport for the live camera feed. */
const vktKioskFullScreenCameraStyle=document.createElement('style');
vktKioskFullScreenCameraStyle.textContent=`
#vkt-kiosk-mode .vkt-kiosk-workspace{height:100dvh!important;min-height:100dvh!important}
#vkt-kiosk-mode .vkt-workspace-head{height:42px!important;min-height:42px!important;padding:2px 9px!important;flex:0 0 42px!important}
#vkt-kiosk-mode .vkt-workspace-body{height:calc(100dvh - 42px)!important;min-height:0!important}
#vkt-kiosk-mode .vkt-live-main{height:100%!important;min-height:0!important;padding:2px!important;gap:4px!important}
#vkt-kiosk-mode .vkt-live-stage{flex:1 1 auto!important;min-height:0!important;height:auto!important;width:100%!important;margin:0!important;border-width:2px!important;border-radius:10px!important}
#vkt-kiosk-mode .vkt-live-stage video{object-fit:cover!important;object-position:center center!important}
#vkt-kiosk-mode .vkt-live-stage #vkt-live-preview{object-fit:contain!important}
#vkt-kiosk-mode .vkt-live-actions{flex:0 0 auto!important;min-height:54px!important;height:54px!important;padding:3px!important;border-width:2px!important;border-radius:12px!important}
#vkt-kiosk-mode #vkt-generate{min-height:44px!important;height:44px!important;padding:6px 12px!important}
#vkt-kiosk-mode .vkt-kiosk-credit,#vkt-kiosk-mode #vkt-kiosk-status{display:none!important}
@media(max-width:700px){
 #vkt-kiosk-mode .vkt-workspace-head{height:42px!important;min-height:42px!important;flex-basis:42px!important}
 #vkt-kiosk-mode .vkt-workspace-body{height:calc(100dvh - 42px)!important}
 #vkt-kiosk-mode .vkt-live-main{padding:2px!important;gap:3px!important}
 #vkt-kiosk-mode .vkt-live-stage{border-width:2px!important;border-radius:9px!important}
 #vkt-kiosk-mode .vkt-live-actions{height:52px!important;min-height:52px!important}
 #vkt-kiosk-mode #vkt-generate{height:44px!important;min-height:44px!important;font-size:14px!important}
}
`;
document.head.append(vktKioskFullScreenCameraStyle);

let vktReviewStyle=document.createElement('style');vktReviewStyle.textContent="\n.vkt-product-reviews{margin-top:24px;padding-top:18px;border-top:1px solid #eadfce}.vkt-review-heading{display:flex;justify-content:space-between;gap:12px;align-items:center}.vkt-review-heading h3{margin:0;color:#702342}.vkt-review-heading p{margin:7px 0;color:#75675f}.vkt-review-stars{color:#b47a20;letter-spacing:2px}.vkt-product-review{padding:13px 0;border-bottom:1px solid #eee3d6}.vkt-product-review strong{display:block;margin-top:5px;color:#57213b}.vkt-product-review p{margin:7px 0;color:#554c46;line-height:1.6}.vkt-product-review small{color:#83766d}.vkt-review-empty{padding:12px;background:#fff8ef;border-radius:10px;color:#75675f}.vkt-review-form{margin-top:18px;padding:16px;border-radius:14px;background:#fff8ef;border:1px solid #eadfce}.vkt-review-form h4{margin:0 0 5px;color:#702342}.vkt-review-form>p{font-size:13px;color:#75675f}.vkt-review-form label{display:block;margin:10px 0;color:#59213c;font-weight:650}.vkt-review-form input,.vkt-review-form textarea,.vkt-review-form select{display:block;width:100%;box-sizing:border-box;padding:10px;border:1px solid #d9c8b5;border-radius:8px;background:#fff;margin-top:5px;font:inherit}.vkt-review-submit{border:0;border-radius:22px;background:#8e174b;color:#fff;padding:10px 18px;font-weight:700;cursor:pointer}.vkt-review-submit:disabled{opacity:.6}.vkt-review-message{display:block;margin-top:9px;color:#702342;font-size:13px}\n";document.head.append(vktReviewStyle);
const vktAccountStyle=document.createElement('style');vktAccountStyle.textContent="#account #vkt-address-form{margin-top:18px;padding:20px;border:1px solid #eadbc5;border-radius:16px;background:linear-gradient(145deg,#fffdf8,#fbf3e7);box-shadow:0 8px 24px rgba(74,23,50,.06)}#account #vkt-address-form h4{margin:0 0 16px;color:#641a3c;font:600 20px Georgia,serif}#account .vkt-address-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}#account .vkt-address-wide{grid-column:1/-1}#account .vkt-field{position:relative;display:block;margin:0!important;min-width:0}#account .vkt-field input,#account .vkt-field textarea{display:block;width:100%;min-width:0;min-height:56px;padding:22px 14px 10px;border:1px solid #ddcfbb;border-radius:11px;background:#fffefa;color:#422b39;font:15px/1.4 Arial,sans-serif;outline:none;box-shadow:0 2px 4px rgba(80,45,35,.025);transition:border-color .18s,box-shadow .18s}#account .vkt-field textarea{min-height:116px;resize:vertical;padding-top:25px}#account .vkt-field span{position:absolute;left:14px;top:17px;max-width:calc(100% - 28px);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#82766b;font:13px Arial,sans-serif;pointer-events:none;transition:all .16s ease}#account .vkt-field input:focus,#account .vkt-field textarea:focus{border-color:#9d124c;box-shadow:0 0 0 3px rgba(157,18,76,.10)}#account .vkt-field input:focus+span,#account .vkt-field input:not(:placeholder-shown)+span,#account .vkt-field textarea:focus+span,#account .vkt-field textarea:not(:placeholder-shown)+span{top:7px;font-size:10px;font-weight:700;letter-spacing:.04em;color:#8d1749}#account .vkt-default-address{display:flex!important;align-items:center;gap:10px;margin:17px 0 0!important;padding:12px 14px;border-radius:10px;background:#f6ecdf;color:#5f3146;font-size:13px}#account .vkt-default-address input{width:18px;height:18px;accent-color:#8e174b;margin:0;flex:0 0 auto}#account .vkt-address-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:16px}#account .vkt-address-actions .btn{min-width:130px}#account .vkt-account-nav{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:9px}#account .vkt-account-nav button{min-width:0;white-space:normal;line-height:1.25;padding:11px 8px}#account .vkt-account-section [data-panel]{min-width:0}#account .vkt-account-section h3,#account .vkt-account-section h4{color:#64203e}#account .vkt-account-section .vkt-field{margin:12px 0!important}#account #vkt-support-form{display:grid;gap:10px;padding:16px;border:1px solid #eadbc5;border-radius:14px;background:#fffaf2}#account #vkt-support-form .vkt-field textarea{min-height:130px}#account .vkt-tryon-history-list{display:grid;gap:12px;max-height:58vh;overflow-y:auto;overscroll-behavior:contain;padding:3px 7px 8px 0}#account .vkt-tryon-history-card{display:grid;gap:10px}#account .vkt-tryon-history-meta{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap}#account .vkt-tryon-delete{border:1px solid #d8c5aa;border-radius:18px;background:#fff8ef;color:#7d2349;padding:6px 11px;font-size:12px;font-weight:700;cursor:pointer}#account .vkt-tryon-delete:disabled{opacity:.55;cursor:wait}#account .vkt-tryon-history-images{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}#account .vkt-tryon-history-images figure{margin:0;min-width:0;padding:8px;border:1px solid #eadbc5;border-radius:10px;background:#fffaf2}#account .vkt-tryon-history-images img{display:block;width:100%;height:190px;object-fit:contain;border-radius:7px;background:#f7f0e7}#account .vkt-tryon-history-images figcaption{margin-top:6px;color:#6f2945;font-size:12px;font-weight:700;text-align:center}#account .vkt-tryon-image-placeholder{display:grid;place-items:center;min-height:150px;padding:12px;border:1px dashed #d8c5aa;border-radius:10px;color:#82766b;text-align:center;font-size:12px}@media(max-width:640px){#account .vkt-address-grid{grid-template-columns:1fr;gap:13px}#account .vkt-address-wide{grid-column:auto}#account #vkt-address-form{padding:14px}#account .vkt-address-actions{display:grid;grid-template-columns:1fr 1fr}#account .vkt-address-actions .btn{width:100%;min-width:0}#account .vkt-account-nav{grid-template-columns:repeat(2,minmax(0,1fr))}}";document.head.append(vktAccountStyle);
const vktSupportPolish=document.createElement('style');vktSupportPolish.textContent=`
#account [data-panel="support"]{padding:18px!important}
#account .vkt-support-heading{display:flex;justify-content:space-between;align-items:center;gap:16px;padding:4px 2px 16px}
#account .vkt-support-eyebrow{font:700 10px Arial,sans-serif;letter-spacing:.14em;color:#9a2858}
#account .vkt-support-heading h3{margin:5px 0 6px;font-size:22px}
#account .vkt-support-heading p{margin:0;color:#766b64;font-size:13px;line-height:1.5}
#account .vkt-support-icon{display:grid;place-items:center;flex:0 0 48px;width:48px;height:48px;border-radius:15px;background:#f6e8ed;color:#8b1b4b;font-size:24px}
#account .vkt-support-layout{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(180px,1fr);gap:12px;align-items:stretch}
#account #vkt-support-form{display:grid;gap:12px;margin:0;padding:16px;border:1px solid #e8d9c8;border-radius:14px;background:linear-gradient(145deg,#fffefa,#fff8ef)}
#account .vkt-support-form-title{display:grid;gap:4px;margin-bottom:2px}
#account .vkt-support-form-title strong{font-size:15px;color:#60203d}
#account .vkt-support-form-title small,#account .vkt-support-form-foot small{font-size:11px;line-height:1.4;color:#81746a}
#account #vkt-support-form .vkt-field{margin:0!important}
#account #vkt-support-form .vkt-field input{min-height:50px}
#account #vkt-support-form .vkt-field textarea{min-height:118px}
#account .vkt-support-form-foot{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
#account .vkt-support-form-foot .btn{min-width:155px}
#account .vkt-support-help{padding:16px;border-radius:14px;background:#f7eee3;border:1px solid #eadbc7;color:#60344a}
#account .vkt-support-help strong{font-size:14px}
#account .vkt-support-help ol{padding-left:18px;margin:12px 0;font-size:12px;line-height:1.8}
#account .vkt-support-help small{font-size:11px;color:#806e66;line-height:1.5}
#account .vkt-support-issues-heading{display:flex;align-items:baseline;justify-content:space-between;gap:10px;margin-top:20px}
#account .vkt-support-issues-heading h4{margin:0}
#account .vkt-support-issues-heading span{font-size:11px;color:#81746a}
#account [data-panel="support"]>.vkt-account-card{padding:13px 15px;background:#fffefa}
@media(max-width:620px){#account [data-panel="support"]{padding:13px!important}#account .vkt-support-layout{grid-template-columns:1fr}#account .vkt-support-heading h3{font-size:19px}#account .vkt-support-form-foot{align-items:stretch}#account .vkt-support-form-foot .btn{width:100%}#account .vkt-support-issues-heading{align-items:flex-start;flex-direction:column}}
`;document.head.append(vktSupportPolish);
const vktNotificationStyle=document.createElement('style');vktNotificationStyle.textContent='#account .vkt-notification-category{margin:18px 0 8px;color:#70183e;font-size:14px;font-weight:750}#account .vkt-notification-category:first-of-type{margin-top:8px}';document.head.append(vktNotificationStyle);

/* Compact customer account panels: override generic form-field spacing inside address sections. */
const vktCompactAccountStyle=document.createElement('style');
vktCompactAccountStyle.textContent=`
#account .vkt-account-section{padding:16px 18px;margin:12px 0;border-radius:14px}
#account .vkt-account-section>h3{font-size:18px;line-height:1.3;margin:0 0 12px}
#account #vkt-address-form{margin-top:12px;padding:16px}
#account #vkt-address-form .vkt-field{margin:0!important}
#account #vkt-address-form .vkt-address-grid{gap:12px}
#account #vkt-address-form .vkt-address-wide{grid-column:auto}
#account #vkt-address-form .vkt-field input{min-height:50px;padding:19px 12px 8px}
#account #vkt-address-form .vkt-field span{left:12px;top:15px;font-size:12px}
#account #vkt-address-form .vkt-field input:focus+span,
#account #vkt-address-form .vkt-field input:not(:placeholder-shown)+span{top:5px;font-size:10px}
#account .vkt-default-address{margin-top:12px!important;padding:9px 12px}
#account .vkt-address-actions{margin-top:12px}
#account .vkt-account-nav{gap:8px;margin:14px 0 18px}
#account .vkt-account-nav button{min-height:42px;padding:9px 8px;font-size:13px}
#account .vkt-account-head{padding:18px 20px;border-radius:14px}
#account .vkt-account-head h2{font-size:clamp(20px,4vw,28px);line-height:1.2;margin:8px 0}
#account .vkt-account-footer{display:flex;gap:10px;flex-wrap:wrap;margin-top:14px}
#account .vkt-account-footer .btn{min-height:42px;padding:10px 18px}
#account #vkt-profile-form{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
#account #vkt-profile-form label{margin:0!important;min-width:0}
#account #vkt-profile-form input{width:100%;box-sizing:border-box;min-height:48px}
#account #vkt-profile-form small,#account #vkt-profile-form button,#account #vkt-profile-message{grid-column:1/-1}
@media(max-width:640px){
 #account .vkt-account-section{padding:13px;margin:10px 0}
 #account #vkt-address-form{padding:13px}
 #account #vkt-address-form .vkt-address-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
 #account #vkt-address-form .vkt-address-wide{grid-column:1/-1}
 #account #vkt-profile-form{grid-template-columns:1fr;gap:10px}
 #account #vkt-profile-form small,#account #vkt-profile-form button,#account #vkt-profile-message{grid-column:auto}
 #account .vkt-account-nav{gap:7px}
 #account .vkt-account-nav button{min-height:40px;padding:8px 5px;font-size:12px}
 #account .vkt-account-footer{display:grid;grid-template-columns:1fr 1fr}
}
`;
document.head.append(vktCompactAccountStyle);

const vktBrandStyle=document.createElement('style');vktBrandStyle.textContent=".vkt-modal-brand{display:flex;align-items:center;gap:12px;margin:0 42px 16px 0;color:#5c1838;font:700 16px Georgia,serif}.vkt-modal-brand img{width:104px;height:58px;object-fit:contain;border-radius:8px;background:#fff8ec}.vkt-account-head{margin-top:4px}@media(max-width:600px){.vkt-modal-brand{gap:8px;font-size:14px}.vkt-modal-brand img{width:82px;height:48px}}";document.head.append(vktBrandStyle);
/* Hide the storefront masthead while the customer account dialog is being scrolled. */
(()=> {
 const css=document.createElement('style');
 css.id='vkt-account-scroll-header-style';
 css.textContent=`
 body.vkt-account-scrolling>header,
 body.vkt-account-scrolling> .site-header,
 body.vkt-account-scrolling> #site-header,
 body.vkt-account-scrolling> .main-header,
 body.vkt-account-scrolling> #main-header,
 body.vkt-account-scrolling> .navbar,
 body.vkt-account-scrolling> #header,
 body.vkt-account-scrolling header.site-header,
 body.vkt-account-scrolling header#site-header,
 body.vkt-account-scrolling .storefront-header,
 body.vkt-account-scrolling #storefront-header {
   transform:translateY(-110%)!important;
   opacity:0!important;
   visibility:hidden!important;
   pointer-events:none!important;
   transition:transform .2s ease,opacity .2s ease,visibility .2s ease!important;
 }
 @media(prefers-reduced-motion:reduce){body.vkt-account-scrolling>header,body.vkt-account-scrolling>.site-header,body.vkt-account-scrolling> #site-header,body.vkt-account-scrolling> .main-header,body.vkt-account-scrolling> #main-header,body.vkt-account-scrolling> .navbar,body.vkt-account-scrolling> #header,body.vkt-account-scrolling header.site-header,body.vkt-account-scrolling header#site-header,body.vkt-account-scrolling .storefront-header,body.vkt-account-scrolling #storefront-header{transition:none!important}}
 `;
 document.head.append(css);
 const account=document.getElementById('account');
 const sync=()=>{
  const panel=account?.querySelector('.modal');
  const active=!!account&&!account.hidden&&getComputedStyle(account).display!=='none';
  document.body.classList.toggle('vkt-account-scrolling',active&&!!panel&&panel.scrollTop>4);
 };
 account?.addEventListener('scroll',sync,true);
 account?.addEventListener('click',()=>requestAnimationFrame(sync));
 document.addEventListener('click',event=>{
  if(event.target?.closest('.signin-tool,[onclick*="showModal"]'))setTimeout(sync,80);
  if(event.target?.closest('#account .vkt-detail-close,#account [data-close],#account .close'))document.body.classList.remove('vkt-account-scrolling');
 },true);
 window.addEventListener('resize',sync,{passive:true});
 const observer=new MutationObserver(sync);
 if(account)observer.observe(account,{attributes:true,attributeFilter:['style','hidden','class']});
 sync();
})();

const reopenLoginAfterRefresh=()=>{
 let shouldOpen=false;
 try{shouldOpen=sessionStorage.getItem('vkt_open_login_after_refresh')==='1';if(shouldOpen)sessionStorage.removeItem('vkt_open_login_after_refresh');}catch(_){}
 if(!shouldOpen)return;
 window.setTimeout(()=>{showModal('account');login();},180);
};
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',()=>{bind();refreshCartBadge();reopenLoginAfterRefresh();},{once:true});else{bind();refreshCartBadge();reopenLoginAfterRefresh();}
fetch(API+'/virtual-tryon/providers').then(r=>r.json()).then(d=>{if(!d.configured)$$('.tryon-pop-cta,#tryonSideDock').forEach(b=>b.addEventListener('click',e=>{e.preventDefault();note(d.message||'Virtual Try-On is not configured yet.');}));}).catch(()=>{});
})();
(()=>{if(document.querySelector('script[data-vkt-chatbot-loader]'))return;const script=document.createElement('script');script.src='/chatbot-widget.js';script.defer=true;script.dataset.vktChatbotLoader='true';document.head.append(script);})();

(()=>{if(document.getElementById('vkt-action-toast-style'))return;const style=document.createElement('style');style.id='vkt-action-toast-style';style.textContent=`
.vkt-action-toast{position:fixed;left:50%;top:24px;z-index:2147483646;max-width:calc(100vw - 32px);padding:12px 22px;border:1px solid #d9c4a8;border-radius:999px;background:linear-gradient(135deg,#fffaf1,#f8ead8);color:#64203e;box-shadow:0 10px 30px rgba(54,25,38,.2);font:700 14px/1.3 Arial,sans-serif;text-align:center;opacity:0;visibility:hidden;transform:translate(-50%,-10px);transition:opacity .18s ease,transform .18s ease,visibility .18s ease;pointer-events:none}
.vkt-action-toast.is-visible{opacity:1;visibility:visible;transform:translate(-50%,0)}
@media(max-width:640px){.vkt-action-toast{top:14px;padding:11px 18px;font-size:13px}}
`;document.head.append(style);})();

(()=>{if(document.getElementById('vkt-product-pagination-style'))return;const style=document.createElement('style');style.id='vkt-product-pagination-style';style.textContent="#vkt-product-load-sentinel{display:flex;justify-content:center;align-items:center;min-height:54px;width:100%;padding:12px;color:var(--vkt-muted,#756b61);font-size:13px;text-align:center;}\n#vkt-product-load-sentinel .vkt-products-loading-indicator:before{content:'';display:inline-block;width:13px;height:13px;margin-right:9px;border:2px solid currentColor;border-right-color:transparent;border-radius:50%;vertical-align:-3px;animation:vktProductSpin .7s linear infinite;}\n@keyframes vktProductSpin{to{transform:rotate(360deg)}}\n@media(max-width:640px){#vkt-product-load-sentinel{min-height:42px;padding:8px;font-size:12px;}}";document.head.append(style);})();

(()=>{if(document.getElementById('vkt-product-set-navigation-style'))return;const style=document.createElement('style');style.id='vkt-product-set-navigation-style';style.textContent=`
.vkt-product-set-nav{display:flex;align-items:center;justify-content:space-between;gap:10px;min-height:34px;margin:8px 0;color:var(--vkt-muted,#756b61);font-size:11px}
.vkt-product-set-arrow{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:28px;padding:4px 9px;border:1px solid #e6d8c9;border-radius:18px;background:#fffaf4;color:#74294b;font:600 11px/1.2 Arial,sans-serif;cursor:pointer}
.vkt-product-set-arrow:disabled{opacity:.35;cursor:not-allowed}
.vkt-product-set-arrow:hover:not(:disabled){background:#f6e9ed;border-color:#d8b8c5}
.vkt-product-set-status{font-size:11px;color:var(--vkt-muted,#756b61)}
.vkt-product-set-sentinel{height:2px;width:100%;pointer-events:none}
@media(max-width:640px){.vkt-product-set-nav{min-height:30px;margin:5px 0}.vkt-product-set-arrow{min-height:26px;padding:4px 8px;font-size:10px}.vkt-product-set-status{font-size:10px}}
`;document.head.append(style);})();


(()=>{if(document.getElementById('vkt-order-pagination-style'))return;const style=document.createElement('style');style.id='vkt-order-pagination-style';style.textContent=`.vkt-order-pagination{display:flex;align-items:center;justify-content:center;gap:14px;padding:14px 0}.vkt-order-pagination[hidden]{display:none!important}.vkt-order-pagination button{display:inline-flex;align-items:center;justify-content:center;width:38px;height:38px;padding:0;border:1px solid #d9c4a6;border-radius:50%;background:#fff;color:#702342;cursor:pointer;transition:background .18s ease,border-color .18s ease,opacity .18s ease}.vkt-order-pagination button:hover:not(:disabled){background:#fff4e8;border-color:#a66b45}.vkt-order-pagination button:disabled{opacity:.35;cursor:not-allowed}.vkt-order-pagination button svg{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}.vkt-order-page-info{min-width:82px;text-align:center;color:#705c62;font-size:13px;font-weight:600}@media(max-width:600px){.vkt-order-pagination{gap:18px;padding:12px 0}.vkt-order-pagination button{width:42px;height:42px}}`;document.head.append(style);})();

/* Final product-card action sizing: never compress or wrap the Add to Cart label. */
(()=>{if(document.getElementById('vkt-add-cart-single-line-style'))return;const style=document.createElement('style');style.id='vkt-add-cart-single-line-style';style.textContent=`
#shop .product .vkt-product-actions{display:flex!important;flex-flow:row wrap!important;align-items:center!important;justify-content:flex-start!important;gap:8px!important;min-width:0!important}
.vkt-product-actions>.vkt-add{box-sizing:border-box!important;display:inline-flex!important;flex:0 0 160px!important;width:160px!important;min-width:160px!important;max-width:160px!important;height:52px!important;min-height:52px!important;padding:0 14px!important;align-items:center!important;justify-content:center!important;white-space:nowrap!important;word-break:normal!important;overflow-wrap:normal!important;hyphens:none!important;text-wrap:nowrap!important;line-height:1!important;font-size:16px!important;letter-spacing:normal!important}
#shop .product .vkt-product-actions>.vkt-wish{flex:0 0 58px!important;width:58px!important;min-width:58px!important}
`;document.head.append(style);})();

/* Compact product-card wishlist control: half-size touch target styling. */
(()=>{if(document.getElementById('vkt-wishlist-compact-style'))return;const style=document.createElement('style');style.id='vkt-wishlist-compact-style';style.textContent=`
#shop .product .vkt-product-actions>.vkt-wish{box-sizing:border-box!important;flex:0 0 40px!important;width:40px!important;min-width:40px!important;max-width:40px!important;height:40px!important;min-height:40px!important;max-height:40px!important;padding:0!important;border-radius:50%!important;display:inline-flex!important;align-items:center!important;justify-content:center!important;font-size:20px!important;line-height:1!important}
`;document.head.append(style);})();


/* Product detail dialog: sit above the site header and keep the complete detail view reachable after returning from Try-On. */
(()=>{const style=document.createElement('style');style.id='vkt-product-detail-viewport-fix';style.textContent=`
#vkt-product-viewer{position:fixed!important;inset:0!important;z-index:2147483000!important;display:none;align-items:center!important;justify-content:center!important;box-sizing:border-box!important;padding:clamp(76px,10vh,112px) 16px 16px!important;overflow-x:hidden!important;overflow-y:auto!important;overscroll-behavior:contain!important;scrollbar-gutter:stable!important;background:rgba(20,24,38,.72)!important}
#vkt-product-viewer[hidden]{display:none!important}
#vkt-product-viewer>.vkt-detail-panel{position:relative!important;box-sizing:border-box!important;width:min(920px,100%)!important;max-width:920px!important;max-height:calc(100dvh - clamp(92px,12vh,128px))!important;min-height:0!important;margin:auto!important;overflow-x:hidden!important;overflow-y:auto!important;overscroll-behavior:contain!important;scrollbar-gutter:stable!important;align-self:center!important}
#vkt-product-viewer .vkt-detail-close{position:sticky!important;top:0!important;z-index:5!important;float:right!important;margin:0 0 -38px auto!important}
#vkt-product-viewer .vkt-detail-copy,#vkt-product-viewer .vkt-detail-gallery{min-width:0!important}
#vkt-product-viewer .vkt-variant-selection-required{border:2px solid #b0004f!important;border-radius:12px!important;background:#fff0f4!important;box-shadow:0 0 0 4px rgba(176,0,79,.14)!important;animation:vktVariantAttention .35s ease-in-out 2}
#vkt-product-viewer .vkt-colour-size-picker.vkt-variant-selection-required{padding:12px!important}
#vkt-product-viewer .vkt-variant-selection-required select,#vkt-product-viewer select.vkt-variant-selection-required{border:2px solid #b0004f!important;outline:2px solid rgba(176,0,79,.16)!important;background:#fff7fa!important}
#vkt-product-viewer .vkt-variant-selection-required:focus{outline:3px solid rgba(176,0,79,.25)!important;outline-offset:2px!important}
@keyframes vktVariantAttention{50%{transform:translateX(3px)}}
@media(max-width:700px){#vkt-product-viewer{align-items:flex-start!important;padding:76px 10px 12px!important}#vkt-product-viewer>.vkt-detail-panel{width:100%!important;max-height:calc(100dvh - 90px)!important;margin:0 auto!important;border-radius:14px!important}#vkt-product-viewer .vkt-detail-close{top:0!important}}
@media(prefers-reduced-motion:reduce){#vkt-product-viewer .vkt-variant-selection-required{animation:none!important}}
`;document.head.append(style);})();


/* Show the complete uploaded product photo in the detail dialog on every screen size. */
(()=>{const style=document.createElement('style');style.id='vkt-product-detail-image-contain-fix';style.textContent=`
#vkt-product-viewer .vkt-detail-gallery{box-sizing:border-box!important;min-width:0!important;min-height:0!important;display:flex!important;flex-direction:column!important;align-items:center!important;justify-content:flex-start!important;gap:12px!important;overflow:visible!important}
#vkt-product-viewer .vkt-detail-gallery img{display:block!important;box-sizing:border-box!important;width:100%!important;height:auto!important;max-width:100%!important;max-height:min(72vh,760px)!important;object-fit:contain!important;object-position:center center!important;flex:0 0 auto!important}
@media(max-width:700px){#vkt-product-viewer .vkt-detail-gallery img{max-height:min(58vh,560px)!important}}
`;document.head.append(style)})();
 
/* Anchor the product-detail close control to the dialog corner, not the gallery grid. */
(()=>{const style=document.createElement('style');style.id='vkt-product-detail-close-corner-fix';style.textContent=`
#vkt-product-viewer>.vkt-detail-panel{position:relative!important}
#vkt-product-viewer .vkt-detail-close{position:absolute!important;top:14px!important;right:14px!important;left:auto!important;bottom:auto!important;float:none!important;display:grid!important;place-items:center!important;width:40px!important;height:40px!important;min-width:40px!important;min-height:40px!important;margin:0!important;padding:0!important;border:1px solid rgba(105,31,61,.18)!important;border-radius:50%!important;background:#fffaf1!important;color:#702342!important;font-size:25px!important;line-height:1!important;z-index:100!important;cursor:pointer!important;box-shadow:0 3px 12px rgba(55,25,35,.12)!important}
#vkt-product-viewer .vkt-detail-close:hover{background:#8e174b!important;color:#fff!important;border-color:#8e174b!important}
#vkt-product-viewer .vkt-detail-close:focus-visible{outline:3px solid rgba(201,155,67,.55)!important;outline-offset:3px!important}
@media(max-width:700px){#vkt-product-viewer .vkt-detail-close{top:10px!important;right:10px!important}}
`;document.head.append(style)})();

/* Ensure the storefront header remains in normal document flow and cannot cover page content. */
(()=>{const style=document.createElement('style');style.id='vkt-header-no-overlap-fix';style.textContent=`
.head{position:relative!important;top:auto!important;inset-block-start:auto!important;z-index:10!important;transform:none!important}
.head~main,.head~#shop,.head~.page-content{scroll-margin-top:12px}
html{scroll-padding-top:12px}
`;document.head.append(style)})();

/* Responsive scanner treatment shared by customer Virtual Try-On and kiosk mode. */
(()=>{const s=document.createElement('style');s.id='vkt-responsive-scanner-glitter-style';s.textContent=`
.vkt-live-stage{position:relative!important;isolation:isolate!important;overflow:hidden!important}
.vkt-live-stage>.vkt-kiosk-processing{position:absolute!important;inset:0!important;width:100%!important;height:100%!important;z-index:10000!important;display:block!important;overflow:hidden!important;pointer-events:none!important;background:rgba(25,12,42,.88)!important}
.vkt-kiosk-processing[hidden]{display:none!important}
.vkt-kiosk-processing .vkt-kiosk-scanline,.vkt-kiosk-processing .vkt-kiosk-scanline-vertical{position:absolute!important;top:-45%!important;left:-18%!important;width:7px!important;height:190%!important;transform:rotate(38deg)!important;transform-origin:center!important;background:linear-gradient(180deg,transparent,#dca5ff 15%,#fff 48%,#ffe6a6 55%,#dca5ff 85%,transparent)!important;box-shadow:0 0 22px 7px #cf6aff,0 0 44px 12px #ffdb8a!important;animation:vktScannerFastDiagonal .58s linear infinite!important;z-index:5!important}
.vkt-kiosk-processing .vkt-kiosk-scanline-vertical{width:4px!important;opacity:.75!important;animation-delay:-.29s!important}
.vkt-kiosk-processing .vkt-kiosk-stars{position:absolute!important;inset:0!important;z-index:7!important;overflow:hidden!important;pointer-events:none!important}
.vkt-kiosk-processing .vkt-kiosk-stars i{position:absolute!important;left:var(--star-x)!important;top:var(--star-y)!important;width:var(--star-size,5px)!important;height:var(--star-size,5px)!important;background:#fff8d8!important;border-radius:50%!important;box-shadow:0 0 8px 3px #f5c4ff,0 0 18px 5px #e6a4ff!important;animation:vktScannerStarZoom 1.05s ease-in-out var(--star-delay) infinite!important}
.vkt-kiosk-processing .vkt-kiosk-glitter-rings{position:absolute!important;inset:0!important;z-index:6!important;overflow:hidden!important;pointer-events:none!important}
.vkt-kiosk-processing .vkt-kiosk-glitter-rings i{position:absolute!important;left:var(--ring-x)!important;top:var(--ring-y)!important;width:clamp(18px,4vw,54px)!important;aspect-ratio:1!important;border:1px solid rgba(255,232,177,.9)!important;border-radius:50%!important;box-shadow:0 0 12px #e7aaff, inset 0 0 8px #fff!important;animation:vktScannerRingZoom 1.7s ease-out var(--ring-delay) infinite!important}
.vkt-kiosk-processing .vkt-kiosk-provider-mark{position:absolute!important;right:10px!important;bottom:10px!important;z-index:12!important;width:18px!important;height:18px!important;display:grid!important;place-items:center!important;border-radius:50%!important;background:#fff!important;color:#64143f!important;font:800 10px/1 Arial,sans-serif!important;box-shadow:0 1px 8px #0008!important}
.vkt-kiosk-processing .vkt-kiosk-processing-footer{position:absolute!important;left:10px!important;bottom:9px!important;z-index:12!important;padding:3px 7px!important;border-radius:12px!important;background:#1b1029cc!important;color:#fff!important;font:600 10px/1.2 Arial,sans-serif!important;letter-spacing:.2px!important}
.vkt-kiosk-processing .vkt-kiosk-credential-line{position:absolute!important;left:10px!important;bottom:30px!important;z-index:12!important;max-width:calc(100% - 24px)!important;color:#fff!important;text-shadow:0 1px 4px #000!important;font:500 9px/1.25 Arial,sans-serif!important;overflow-wrap:anywhere!important}
.vkt-kiosk-processing .vkt-kiosk-processing-label{bottom:clamp(52px,8vh,76px)!important;z-index:11!important}
@keyframes vktScannerFastDiagonal{0%{left:-20%;opacity:.2}8%{opacity:1}92%{opacity:1}100%{left:120%;opacity:.2}}
@keyframes vktScannerStarZoom{0%,100%{opacity:0;transform:scale(.2) rotate(0)}25%,70%{opacity:1;transform:scale(1.8) rotate(70deg)}}
@keyframes vktScannerRingZoom{0%{opacity:0;transform:scale(.15)}18%{opacity:.95}100%{opacity:0;transform:scale(2.4)}}
@media(max-width:700px){.vkt-kiosk-processing .vkt-kiosk-processing-label{bottom:58px!important;font-size:11px!important}.vkt-kiosk-processing .vkt-kiosk-processing-footer{font-size:9px!important;left:7px!important;bottom:7px!important}.vkt-kiosk-processing .vkt-kiosk-credential-line{left:7px!important;bottom:25px!important;font-size:8px!important}.vkt-kiosk-processing .vkt-kiosk-provider-mark{right:7px!important;bottom:7px!important}}
@media(prefers-reduced-motion:reduce){.vkt-kiosk-processing .vkt-kiosk-scanline,.vkt-kiosk-processing .vkt-kiosk-scanline-vertical,.vkt-kiosk-processing .vkt-kiosk-stars i,.vkt-kiosk-processing .vkt-kiosk-glitter-rings i{animation-duration:5s!important}}

/* The same full-frame animated scanner is used in customer try-on and kiosk mode. */
.vkt-live-stage{position:relative!important;isolation:isolate!important;overflow:hidden!important}
.vkt-live-stage>.vkt-kiosk-processing{position:absolute!important;inset:0!important;width:100%!important;height:100%!important;z-index:10000!important;display:block!important;overflow:hidden!important;pointer-events:none!important;background:rgba(25,12,42,.88)!important}
.vkt-kiosk-processing[hidden]{display:none!important}
.vkt-kiosk-processing .vkt-kiosk-source-image{position:absolute!important;inset:0!important;width:100%!important;height:100%!important;object-fit:cover!important;opacity:.34!important;filter:saturate(1.08)!important}
.vkt-kiosk-processing .vkt-kiosk-processing-label{position:absolute!important;left:50%!important;bottom:clamp(52px,8vh,76px)!important;transform:translateX(-50%)!important;max-width:90%!important;text-align:center!important;color:#fff!important;font:700 clamp(14px,2.5vw,22px)/1.25 Arial,sans-serif!important;letter-spacing:.04em!important;text-shadow:0 2px 12px #17091f,0 0 18px #e5a8ff!important;white-space:nowrap!important;animation:vktLookPulse 1.25s ease-in-out infinite!important}
.vkt-kiosk-processing .vkt-kiosk-processing-label::after{content:"";display:inline-block;width:1.2em;text-align:left;animation:vktLookDots 1.2s steps(4,end) infinite}
@keyframes vktLookPulse{0%,100%{opacity:.72;text-shadow:0 2px 10px #17091f,0 0 10px #d99aff}50%{opacity:1;text-shadow:0 2px 12px #17091f,0 0 24px #ffe2a6}}
@keyframes vktLookDots{0%{content:""}25%{content:"."}50%{content:".."}75%,100%{content:"..."}}
@media(max-width:700px){.vkt-kiosk-processing .vkt-kiosk-processing-label{bottom:58px!important;font-size:11px!important}}
@media(prefers-reduced-motion:reduce){.vkt-kiosk-processing .vkt-kiosk-processing-label{animation:none!important}.vkt-kiosk-processing .vkt-kiosk-processing-label::after{animation:none!important;content:"..."!important}}
`;document.head.append(s)})();


/* Mobile product-detail viewport and consistent review-submit touch target. */
(()=>{if(document.getElementById('vkt-mobile-detail-review-fix'))return;const style=document.createElement('style');style.id='vkt-mobile-detail-review-fix';style.textContent=`
@media(max-width:700px){
 #vkt-product-viewer{
  position:fixed!important;inset:0!important;
  width:100vw!important;height:100vh!important;height:100dvh!important;
  box-sizing:border-box!important;
  display:none;align-items:flex-start!important;justify-content:center!important;
  padding: max(10px,env(safe-area-inset-top)) 10px max(12px,env(safe-area-inset-bottom))!important;
  overflow-x:hidden!important;overflow-y:auto!important;
  overscroll-behavior:contain!important;
 }
 #vkt-product-viewer[style*="display: flex"],
 #vkt-product-viewer[style*="display:flex"]{display:flex!important}
 #vkt-product-viewer>.vkt-detail-panel{
  width:100%!important;max-width:100%!important;
  max-height:calc(100dvh - max(22px,env(safe-area-inset-top) + env(safe-area-inset-bottom) + 22px))!important;
  min-height:0!important;height:auto!important;
  margin:0 auto!important;align-self:flex-start!important;
  overflow-x:hidden!important;overflow-y:auto!important;
  overscroll-behavior:contain!important;
  -webkit-overflow-scrolling:touch!important;
 }
 #vkt-product-viewer .vkt-detail-gallery,
 #vkt-product-viewer .vkt-detail-copy{min-width:0!important;max-width:100%!important}
 .vkt-review-submit{
  box-sizing:border-box!important;display:inline-flex!important;
  align-items:center!important;justify-content:center!important;
  min-height:56px!important;height:56px!important;
  padding:10px 20px!important;border-radius:32px!important;
  line-height:1.2!important;font-size:clamp(14px,4vw,17px)!important;
  font-weight:700!important;white-space:nowrap!important;
 }
}
`;document.head.append(style);})();


/* Customer Try-On navigation: return to the originating product detail. */
(()=>{if(document.getElementById('vkt-back-product-responsive-style'))return;const style=document.createElement('style');style.id='vkt-back-product-responsive-style';style.textContent=`
#vkt-kiosk-mode .vkt-live-actions{display:flex!important;align-items:center!important;justify-content:center!important;gap:12px!important;flex-wrap:nowrap!important}
#vkt-kiosk-mode #vkt-back-product{display:inline-flex!important;align-items:center!important;justify-content:center!important;min-height:64px!important;height:64px!important;padding:12px 24px!important;border:1px solid #c99b43!important;border-radius:40px!important;background:#fffaf1!important;color:#702342!important;font-size:clamp(13px,1.5vw,20px)!important;font-weight:800!important;white-space:nowrap!important;box-shadow:0 5px 10px rgba(75,22,125,.12)!important}
#vkt-kiosk-mode #vkt-back-product[hidden]{display:none!important}
@media(max-width:700px){
 #vkt-kiosk-mode .vkt-live-actions{min-height:0!important;height:auto!important;flex-direction:column!important;align-items:stretch!important;justify-content:center!important;gap:10px!important;padding:10px 12px!important}
 #vkt-kiosk-mode #vkt-generate,#vkt-kiosk-mode #vkt-back-product{width:100%!important;min-width:0!important;max-width:none!important;min-height:56px!important;height:56px!important;padding:10px 16px!important;font-size:16px!important}
}
`;document.head.append(style);})();


/* Responsive diagonal offer ribbon on discounted product photos. */
(()=>{if(document.getElementById('vkt-product-offer-ribbon-style'))return;const style=document.createElement('style');style.id='vkt-product-offer-ribbon-style';style.textContent=`
#shop .product .vkt-product-image-trigger{position:relative!important;display:block!important;overflow:hidden!important;isolation:isolate!important}
#shop .product .vkt-product-image-trigger>.vkt-offer-badge{position:absolute!important;top:17px!important;right:-43px!important;z-index:3!important;display:block!important;box-sizing:border-box!important;width:154px!important;padding:8px 4px!important;transform:rotate(45deg)!important;background:linear-gradient(135deg,#8f123f,#65102f)!important;border:1px solid #e5c88f!important;box-shadow:0 3px 9px rgba(36,12,23,.28)!important;color:#fff8e9!important;font:800 12px/1.1 Arial,sans-serif!important;letter-spacing:.045em!important;text-align:center!important;text-shadow:0 1px 1px rgba(0,0,0,.2)!important;pointer-events:none!important}
@media(max-width:640px){#shop .product .vkt-product-image-trigger>.vkt-offer-badge{top:14px!important;right:-48px!important;width:145px!important;padding:7px 3px!important;font-size:10px!important}}
`;document.head.append(style);})();

(()=>{if(document.getElementById('vkt-tryon-no-diagonal-scan-style'))return;const style=document.createElement('style');style.id='vkt-tryon-no-diagonal-scan-style';style.textContent=`
/* Remove diagonal scanning beams while preserving the star, glitter, glow and zoom effects. */
#vkt-kiosk-mode .vkt-kiosk-processing>.vkt-kiosk-scanline,#vkt-kiosk-mode .vkt-kiosk-processing>.vkt-kiosk-scanline-vertical,.vkt-kiosk-processing>.vkt-kiosk-scanline,.vkt-kiosk-processing>.vkt-kiosk-scanline-vertical{display:none!important;animation:none!important}
.vkt-tryon-wait-message{position:absolute;z-index:2147483647;left:50%;top:50%;transform:translate(-50%,-50%);width:max-content;max-width:calc(100% - 28px);padding:12px 18px;border:1px solid rgba(255,255,255,.75);border-radius:24px;background:rgba(88,14,55,.92);color:#fff;font:700 clamp(13px,2vw,17px)/1.4 Arial,sans-serif;text-align:center;box-shadow:0 8px 28px rgba(0,0,0,.25);pointer-events:none}
#vkt-kiosk-mode .vkt-kiosk-processing-label{left:50%!important;bottom:clamp(14px,4vh,36px)!important;transform:translateX(-50%)!important;width:max-content!important;max-width:calc(100% - 24px)!important;padding:10px 14px!important;border-radius:24px!important;background:rgba(88,14,55,.92)!important;color:#fff!important;font-size:clamp(12px,2vw,16px)!important;white-space:normal!important;text-align:center!important}
#vkt-kiosk-mode .vkt-kiosk-provider-mark,#vkt-kiosk-mode .vkt-kiosk-processing-footer,#vkt-kiosk-mode .vkt-kiosk-credential-line{display:none!important}
@media(max-width:640px){.vkt-tryon-wait-message{padding:10px 13px;font-size:13px;max-width:calc(100% - 18px)}}
`;document.head.append(style);})();


/* Mobile camera permission recovery control. */
(()=>{if(document.getElementById("vkt-camera-enable-style"))return;const style=document.createElement("style");style.id="vkt-camera-enable-style";style.textContent=`#vkt-live-empty{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px;text-align:center}#vkt-enable-camera{display:inline-flex;align-items:center;justify-content:center;min-height:46px;padding:10px 22px;border:0;border-radius:28px;background:linear-gradient(135deg,#8e174b,#641080);color:#fff;font:700 15px Arial,sans-serif;cursor:pointer;touch-action:manipulation}#vkt-enable-camera[hidden]{display:none!important}#vkt-enable-camera:disabled{opacity:.65;cursor:wait}#vkt-kiosk-status.is-error{display:block!important;color:#a01835!important;font-weight:700!important}`;document.head.append(style)})();

/* Camera starts automatically; no manual permission/retry control is shown. */
(()=>{const style=document.createElement('style');style.textContent='#vkt-enable-camera{display:none!important}';document.head.append(style)})();

/* Kiosk result controls and progress overlay adapt to PC, tablet and phones. */
(()=>{if(document.getElementById('vkt-kiosk-result-responsive'))return;const style=document.createElement('style');style.id='vkt-kiosk-result-responsive';style.textContent=`
#vkt-kiosk-mode .vkt-back-live-overlay{display:inline-flex!important;visibility:visible!important;opacity:1!important;position:absolute!important;top:12px!important;right:12px!important;left:auto!important;bottom:auto!important;z-index:40!important;min-height:44px!important;padding:10px 18px!important;white-space:nowrap!important;pointer-events:auto!important}
#vkt-kiosk-mode .vkt-kiosk-processing{position:absolute!important;inset:0!important;z-index:15!important;display:grid!important;place-items:center!important;overflow:hidden!important}
#vkt-kiosk-mode .vkt-kiosk-processing-label{left:50%!important;bottom:clamp(14px,4vh,36px)!important;transform:translateX(-50%)!important;width:max-content!important;max-width:calc(100% - 24px)!important;white-space:normal!important;text-align:center!important;font-size:clamp(13px,2vw,19px)!important;padding:12px 18px!important}
#vkt-kiosk-mode .vkt-kiosk-stars{pointer-events:none!important}
@media(max-width:700px){#vkt-kiosk-mode .vkt-back-live-overlay{top:8px!important;right:8px!important;min-height:40px!important;padding:8px 12px!important;font-size:12px!important}#vkt-kiosk-mode .vkt-kiosk-processing-label{bottom:12px!important;max-width:calc(100% - 18px)!important;padding:9px 12px!important;font-size:13px!important}#vkt-kiosk-mode .vkt-generated-qr-wrap{right:10px!important;bottom:64px!important;transform:scale(.86);transform-origin:bottom right}#vkt-kiosk-mode .vkt-generated-download{right:10px!important;bottom:10px!important;font-size:11px!important;padding:8px 11px!important}}
@media(min-width:701px) and (max-width:1100px){#vkt-kiosk-mode .vkt-back-live-overlay{top:10px!important;right:10px!important}}
`;document.head.append(style)})();


(()=>{if(document.getElementById('vkt-colour-media-gallery-style'))return;const style=document.createElement('style');style.id='vkt-colour-media-gallery-style';style.textContent="\n/* Product colour gallery supports responsive image and video media. */\n#vkt-product-viewer .vkt-detail-gallery video{display:block;width:100%;height:auto;max-width:100%;max-height:min(72vh,760px);object-fit:contain;background:#160d12;border-radius:10px}\n#vkt-product-viewer .vkt-detail-gallery .vkt-colour-media-empty{width:100%;padding:32px 16px;text-align:center;border:1px dashed #c9b38b;border-radius:12px;color:#70536a;background:#fffaf2}\n@media(max-width:700px){#vkt-product-viewer .vkt-detail-gallery video{max-height:min(58vh,560px)}}\n";document.head.append(style)})();
