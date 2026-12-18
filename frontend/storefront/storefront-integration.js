(() => {
const API='/api/v1', $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
let token=localStorage.getItem('vkt_access_token')||'', products=[], categories=[];
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const money=n=>new Intl.NumberFormat('en-IN',{style:'currency',currency:'INR'}).format(Number(n||0));
async function api(path,opt={}){let h={'Content-Type':'application/json',...(opt.headers||{})};if(token)h.Authorization='Bearer '+token;let r=await fetch(API+path,{...opt,headers:h}),d=await r.json().catch(()=>({}));if(!r.ok)throw Error(d.detail||'Request failed ('+r.status+')');return d;}
function note(m){if(typeof window.notify==='function')window.notify(m);else alert(m);}
function image(p){let x=(p.images||[]).find(i=>i.is_primary)||(p.images||[])[0];return x?(x.image_path.startsWith('/')||x.image_path.startsWith('http')?x.image_path:'/media/'+x.image_path):'';}
async function load(){
 try{
  let q=new URLSearchParams({limit:'60',sort:'newest'}),term=$('#q')?.value.trim();
  if(term)q.set('q',term);
  if(window.vktCategory)q.set('category',window.vktCategory);
  products=await api('/products?'+q);
  let grid=$('#shop .products');if(!grid)return;
  grid.innerHTML=products.length?products.map(p=>{
   let im=image(p),price=p.campaign_price??p.sale_price??p.price;
   let variants=p.variants||[], variantUI=variants.length?'<label class="vkt-variant-label">Choose size / variant<select class="vkt-variant" required><option value="">Select an option</option>'+variants.map(v=>'<option value="'+v.id+'" '+(Number(v.stock_quantity)<=0?'disabled':'')+'>'+esc(v.variant_type+': '+v.variant_value)+(Number(v.stock_quantity)<=0?' — Out of stock':'')+'</option>').join('')+'</select></label>':'';
   let unavailable=variants.length?variants.every(v=>Number(v.stock_quantity)<=0):Number(p.stock_quantity)<=0;
   return '<article class="product" data-id="'+p.id+'">'+(im?'<img loading="lazy" src="'+esc(im)+'" alt="'+esc(p.name)+'">':'')+'<h3>'+esc(p.name)+'</h3><p>'+esc(p.description||p.category||'')+'</p>'+variantUI+'<strong>'+money(price)+'</strong>'+(Number(p.discount_amount)>0?'<small> '+esc(p.campaign_name||'Offer')+'</small>':'')+'<button class="vkt-add" type="button" '+(unavailable?'disabled':'')+'>'+(unavailable?'Out of Stock':'Add to Cart')+'</button><button class="vkt-wish" type="button">♡</button><button class="vkt-tryon" type="button">Virtual Try-On</button></article>';
  }).join(''):'<p>No products found.</p>';
  $$('#shop .product').forEach(card=>{let p=products.find(x=>x.id===Number(card.dataset.id));$('.vkt-add',card).onclick=()=>{let sel=$('.vkt-variant',card);if((p.variants||[]).length&&!sel.value){note('Please select a size or variant.');sel.focus();return;}add(p,sel?.value?Number(sel.value):null);};$('.vkt-wish',card).onclick=()=>wish(p);$('.vkt-tryon',card).onclick=()=>tryOn(p);});
 }catch(e){note('Unable to load catalogue: '+e.message);}
}
async function loadCategories(){
 try{categories=await api('/products/categories');}catch(e){categories=[];}
 $$('.cat').forEach(b=>b.addEventListener('click',()=>{
  let label=b.textContent.trim().toLowerCase();
  let match=categories.find(c=>String(c.name).trim().toLowerCase()===label)||categories.find(c=>String(c.name).trim().toLowerCase().includes(label)||label.includes(String(c.name).trim().toLowerCase()));
  window.vktCategory=match?match.name:'';
  load();
 }));
}
function login(){
 const box=$('#account .modal');if(!box){note('Account sign-in is unavailable.');return;}
 const render=mode=>{
  const reg=mode==='register';
  box.innerHTML='<button class="x" onclick="hideModal(\'account\')">×</button><h2>'+(reg?'Create Account':'My Account')+'</h2><form id="vkt-auth">'+(reg?'<label>Full name<input name="full_name" required></label><label>Mobile number<input name="phone" type="tel"></label>':'')+'<label>Email<input name="email" type="email" required></label><label>Password<input name="password" type="password" required '+(reg?'minlength="12"':'')+'></label><button class="btn">'+(reg?'Create Account':'Sign In')+'</button></form><p>'+(reg?'Already registered?':'New customer?')+' <a href="#" id="vkt-auth-switch">'+(reg?'Sign in':'Create an account')+'</a></p>';
  $('#vkt-auth').onsubmit=async e=>{e.preventDefault();try{let data=Object.fromEntries(new FormData(e.target));let d=await api(reg?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(data)});token=d.access_token;localStorage.setItem('vkt_access_token',token);hideModal('account');note('Welcome to VKT Silks & Sarees.');}catch(x){note(x.message);}};
  $('#vkt-auth-switch').onclick=e=>{e.preventDefault();render(reg?'login':'register');};
 };
 render('login');showModal('account');
}
function ensureLogin(){if(token)return true;login();return false;}
async function add(p,variantId){
 if(!ensureLogin())return;
 try{await api('/cart/items',{method:'POST',body:JSON.stringify({product_id:p.id,...(variantId?{variant_id:variantId}:{}),quantity:1})});note('Added to cart.');}
 catch(e){note(e.message);}
}
async function wish(p){if(!ensureLogin())return;try{await api('/wishlist',{method:'POST',body:JSON.stringify({product_id:p.id})});note('Added to wishlist.');}catch(e){note(e.message);}}

async function tryOn(product){
 if(!ensureLogin())return;
 const input=document.createElement('input');
 input.type='file';input.accept='image/jpeg,image/png,image/webp';
 input.onchange=async()=>{
  const file=input.files?.[0];if(!file)return;
  if(file.size>10*1024*1024){note('Please select a photo smaller than 10 MB.');return;}
  if(!window.confirm('I consent to VKT processing my photograph for this virtual try-on. The image will be used to generate and display my try-on result. Continue?'))return;
  const data=new FormData();data.append('product_id',String(product.id));data.append('consent','true');data.append('person_image',file);
  try{
   note('Creating your virtual try-on. Please wait…');
   const response=await fetch(API+'/virtual-tryon/jobs',{method:'POST',headers:{Authorization:'Bearer '+token},body:data});
   const result=await response.json().catch(()=>({}));
   if(!response.ok)throw Error(result.detail||'Virtual Try-On failed.');
   const imageResponse=await fetch(result.result_url,{headers:{Authorization:'Bearer '+token}});
   if(!imageResponse.ok)throw Error('The generated image could not be loaded.');
   const blob=await imageResponse.blob(),url=URL.createObjectURL(blob);
   let modal=document.getElementById('vkt-tryon-viewer');
   if(!modal){modal=document.createElement('div');modal.id='vkt-tryon-viewer';modal.innerHTML='<div><button type="button" aria-label="Close">×</button><h2>Your VKT Virtual Try-On</h2><img alt="Virtual try-on result"><a download="vkt-virtual-tryon.jpg">Download image</a></div>';document.body.append(modal);}
   modal.querySelector('img').src=url;modal.querySelector('a').href=url;modal.style.display='flex';
   modal.querySelector('button').onclick=()=>{modal.style.display='none';URL.revokeObjectURL(url);};
  }catch(error){note(error.message||'Virtual Try-On failed. Please retry.');}
 };
 input.click();
}
;