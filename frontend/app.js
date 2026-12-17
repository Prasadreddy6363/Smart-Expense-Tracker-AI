const $ = id => document.getElementById(id);
let currentUser = null;
const palette = ['#21c7b7','#62a8ff','#ffc857','#a891ff','#ff7285','#49d6a1','#42c8e7','#ff9d66'];
const colors = {};
const fmt = value => new Intl.NumberFormat('en-IN', {style:'currency',currency:'INR',minimumFractionDigits:2}).format(value || 0);
const monthNow = () => new Date().toISOString().slice(0,7);

function showToast(message, error=false) {
  const toast=$('toast'); toast.textContent=message; toast.className='show'+(error?' error':'');
  clearTimeout(toast.timer); toast.timer=setTimeout(()=>toast.className='',3500);
}
function esc(value) { return String(value).replace(/[&<>"']/g, ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch])); }
function colorFor(name) { if(!colors[name]) colors[name]=palette[Object.keys(colors).length%palette.length]; return colors[name]; }

function normalizeReceiptDraft(result) {
  const text=result.extracted_text||'';
  const brand=text.match(/^\s*([A-Z][A-Z0-9&'-]{1,})\s+(?:APPAREL|CLOTHING|FASHION|STORES?|RETAIL)\b/im);
  const ignoredTitle=/smart\s+expense\s+tracker|dashboard|overview|transactions|reports|ai\s+assistant|copyright|github|browser|search|invoice|^chat$/i;
  const urlOrToken=/https?:|www\.|(?:token|bill_no|invoice_no)=|[?&=]|[A-Za-z0-9_-]{18,}/i;
  const cleanedTitle=String(result.title||'').replace(/^[©®™\s]+/u,'').trim();
  const textTitle=text.split(/\r?\n/).map(line=>line.replace(/^[©®™\s]+/u,'').trim())
    .find(line=>line.length>=4&&(line.match(/[A-Za-z]/g)||[]).length>=3&&!ignoredTitle.test(line)&&!urlOrToken.test(line)&&!/^\d/i.test(line));
  const amountLabels=[
    /net\s+invoice\s+(?:amt|amount)\s*[:\-]?\s*(?:₹|INR|Rs\.?|\$)?\s*([\d,]+(?:\.\d{1,2})?)/i,
    /total\s+invoice\s+amount\s*[:\-]?\s*(?:₹|INR|Rs\.?|\$)?\s*([\d,]+(?:\.\d{1,2})?)/i,
    /(?:amount|amt)\s+incl\.?\s*gst\s*[:\-]?\s*(?:₹|INR|Rs\.?|\$)?\s*([\d,]+(?:\.\d{1,2})?)/i,
    /(?:grand\s+total|amount\s+due|amount\s+payable|total\s+due|net\s+total)\s*[:\-]?\s*(?:₹|INR|Rs\.?|\$)?\s*([\d,]+(?:\.\d{1,2})?)/i
  ];
  let amount=null;
  for(const pattern of amountLabels){const match=text.match(pattern);if(match){amount=Number(match[1].replace(/,/g,''));break;}}
  const isoDate=text.match(/\b(\d{4}-\d{2}-\d{2})\b/);
  const hasShirt=/\b(?:shirt|t[- ]?shirt|tshirt|tee)\b/i.test(text);
  return {
    title:brand?.[1]?.trim()||(cleanedTitle&&!ignoredTitle.test(cleanedTitle)&&!urlOrToken.test(cleanedTitle)?cleanedTitle:'')||textTitle||'Receipt',
    amount:amount??(Number(result.amount)||''),
    category:hasShirt?'Shirt':(result.category||'Other'),
    date:isoDate?.[1]||result.date||new Date().toISOString().slice(0,10),
    text
  };
}

async function api(path, options={}) {
  const headers={...(options.body instanceof FormData?{}:{'Content-Type':'application/json'}),...(options.headers||{})};
  const response=await fetch(path,{credentials:'same-origin',...options,headers});
  if(response.status===204) return null;
  const contentType=response.headers.get('content-type')||'';
  const body=contentType.includes('json')?await response.json():await response.text();
  if(!response.ok) throw new Error(typeof body==='object'?(body.detail||JSON.stringify(body)):body);
  return body;
}

async function account(action) {
  const username=$('login-input').value.trim().toLowerCase();
  const password=$('password-input').value;
  const error=$('login-error'); error.style.display='none';
  if(!/^[a-z0-9_-]{1,32}$/.test(username)) { error.textContent='Use 1–32 letters, digits, underscores, or hyphens.'; error.style.display='block'; return; }
  if(password.length<8) { error.textContent='Password must contain at least 8 characters.'; error.style.display='block'; return; }
  try { const result=await api('/auth/'+action,{method:'POST',body:JSON.stringify({username,password})}); currentUser=result.username; enterApp(); }
  catch(e) { error.textContent=e.message; error.style.display='block'; }
}

function enterApp() {
  $('login-screen').style.display='none'; $('app').style.display='block';
  $('user-name-display').textContent=currentUser; $('user-avatar').textContent=currentUser[0].toUpperCase();
  $('date').value=new Date().toISOString().slice(0,10); $('recurring-date').value=$('date').value;
  refreshAll();
  api('/assistant/status').then(s=>{if(!s.assistant_available){$('ai-unavailable').style.display='block';$('ai-available').style.display='none';}}).catch(()=>{});
}
async function logout() { try { await api('/auth/logout',{method:'POST'}); } catch(_) {} currentUser=null; $('app').style.display='none'; $('login-screen').style.display='flex'; $('login-input').value=''; $('password-input').value=''; }

function renderExpenses(rows) {
  const body=$('expense-tbody'); $('stat-count').textContent=rows.length;
  if(!rows.length){body.innerHTML='<tr><td colspan="6"><div class="empty-state"><div class="icon">🧾</div><p>No expenses found.</p></div></td></tr>';return;}
  body.innerHTML=rows.map(e=>`<tr><td>${e.id}</td><td>${esc(e.title)}</td><td class="amount-cell">${fmt(e.amount)}</td><td><span class="badge" style="background:${colorFor(e.category)}22;color:${colorFor(e.category)}">${esc(e.category)}</span></td><td>${esc(e.date)}</td><td><button class="btn btn-secondary" onclick="editExpense(${e.id})">Edit</button> <button class="btn btn-danger" onclick="deleteExpense(${e.id})">Delete</button></td></tr>`).join('');
}
function renderSummary(summary) {
  $('stat-total').textContent=fmt(summary.overall_total); const categories=summary.by_category||{};
  $('stat-cats').textContent=Object.keys(categories).length;
  $('cat-list').innerHTML=Object.entries(categories).length?Object.entries(categories).sort((a,b)=>b[1]-a[1]).map(([c,v])=>`<li class="cat-item"><span class="name">${esc(c)}</span><div class="bar-wrap"><div class="bar" style="width:${summary.overall_total?(v/summary.overall_total*100):0}%;background:${colorFor(c)}"></div></div><span class="amt">${fmt(v)}</span></li>`).join(''):'<li>No data yet.</li>';
  const select=$('filter-cat'),previous=select.value; select.innerHTML='<option value="">All categories</option>'+Object.keys(categories).sort().map(c=>`<option value="${esc(c)}">${esc(c)}</option>`).join(''); select.value=previous;
  $('cat-suggestions').innerHTML=Object.keys(categories).map(c=>`<option value="${esc(c)}">`).join('');
}
async function loadExpenses() {
  const params=new URLSearchParams(); if($('filter-cat').value)params.set('category',$('filter-cat').value);if($('filter-search').value.trim())params.set('search',$('filter-search').value.trim());
  const [rows,summary]=await Promise.all([api('/expenses?'+params),api('/expenses/totals/summary')]);renderExpenses(rows);renderSummary(summary);
}
async function refreshAll() { try { await Promise.all([loadExpenses(),loadBudgets(),loadRecurring(),loadReports()]); } catch(e) { showToast(e.message,true); } }

async function deleteExpense(id) { if(!confirm(`Delete expense #${id}?`))return;try{await api(`/expenses/${id}`,{method:'DELETE'});showToast('Expense deleted');await refreshAll();}catch(e){showToast(e.message,true);} }
async function editExpense(id) {
  try {
    const e=await api(`/expenses/${id}`); const title=prompt('Expense title',e.title); if(title===null)return;
    const amount=prompt('Amount in ₹',e.amount); if(amount===null)return;
    const category=prompt('Category',e.category); if(category===null)return;
    const date=prompt('Date (YYYY-MM-DD)',e.date); if(date===null)return;
    await api(`/expenses/${id}`,{method:'PUT',body:JSON.stringify({title,amount:Number(amount),category,date})});showToast('Expense updated');await refreshAll();
  }catch(error){showToast(error.message,true);}
}
window.deleteExpense=deleteExpense; window.editExpense=editExpense;

async function loadBudgets() {
  const budgets=await api('/budgets?month='+monthNow());
  $('budget-list').innerHTML=budgets.length?budgets.map(b=>`<li class="budget-item"><strong>${esc(b.category)}</strong><span style="float:right">${fmt(b.spent)} / ${fmt(b.amount)}</span><div class="budget-track"><div class="budget-fill ${b.percent>=100?'over':''}" style="width:${Math.min(b.percent,100)}%"></div></div><small>${b.percent.toFixed(1)}% used · ${b.remaining<0?fmt(-b.remaining)+' over':fmt(b.remaining)+' left'}</small> <button class="btn btn-danger" onclick="removeBudget(${b.id})">Remove</button></li>`).join(''):'<li>No budgets set for this month.</li>';
}
async function removeBudget(id){try{await api('/budgets/'+id,{method:'DELETE'});await loadBudgets();}catch(e){showToast(e.message,true);}}
window.removeBudget=removeBudget;
$('budget-form').addEventListener('submit',async e=>{e.preventDefault();try{await api('/budgets',{method:'POST',body:JSON.stringify({category:$('budget-category').value,month:monthNow(),amount:Number($('budget-amount').value)})});$('budget-form').reset();await loadBudgets();showToast('Budget saved');}catch(err){showToast(err.message,true);}});

async function loadRecurring(){const rows=await api('/recurring');$('recurring-list').innerHTML=rows.length?rows.map(r=>`<li class="cat-item"><span>${esc(r.title)} · ${esc(r.cadence)} · next ${esc(r.next_date)}</span><strong>${fmt(r.amount)}</strong><button class="btn btn-danger" onclick="removeRecurring(${r.id})">Remove</button></li>`).join(''):'<li>No recurring rules yet.</li>';}
async function removeRecurring(id){try{await api('/recurring/'+id,{method:'DELETE'});await refreshAll();}catch(e){showToast(e.message,true);}}
window.removeRecurring=removeRecurring;
$('recurring-form').addEventListener('submit',async e=>{e.preventDefault();const payload={title:$('recurring-title').value,amount:Number($('recurring-amount').value),category:$('recurring-category').value,cadence:$('recurring-cadence').value,start_date:$('recurring-date').value};try{await api('/recurring',{method:'POST',body:JSON.stringify(payload)});$('recurring-form').reset();$('recurring-date').value=new Date().toISOString().slice(0,10);await refreshAll();showToast('Recurring expense scheduled');}catch(err){showToast(err.message,true);}});

function drawChart(points) {
  const canvas=$('trend-chart'),box=canvas.getBoundingClientRect();
  if(!box.width||!box.height)return;
  const scale=window.devicePixelRatio||1;canvas.width=Math.round(box.width*scale);canvas.height=Math.round(box.height*scale);
  const ctx=canvas.getContext('2d');ctx.setTransform(scale,0,0,scale,0,0);
  const w=box.width,h=box.height,pad={l:70,r:18,t:30,b:58},plotW=w-pad.l-pad.r,plotH=h-pad.t-pad.b;
  ctx.clearRect(0,0,w,h);
  const maxValue=Math.max(0,...points.map(p=>Number(p.total)||0));
  const roughStep=(maxValue||1)/4,base=10**Math.floor(Math.log10(roughStep));
  const fraction=roughStep/base,step=(fraction<=1?1:fraction<=2?2:fraction<=5?5:10)*base;
  const ceiling=Math.max(step,Math.ceil(maxValue/step)*step),slot=plotW/Math.max(points.length,1),barW=Math.min(36,slot*.58);
  const compact=n=>n>=10000000?`₹${(n/10000000).toFixed(n%10000000?1:0)}Cr`:n>=100000?`₹${(n/100000).toFixed(n%100000?1:0)}L`:n>=1000?`₹${(n/1000).toFixed(n%1000?1:0)}k`:`₹${Number(n.toFixed(n<10?1:0)).toLocaleString('en-IN')}`;
  ctx.font='12px Segoe UI, sans-serif';ctx.textBaseline='middle';
  for(let tick=0;tick<=ceiling;tick+=step){
    const y=pad.t+plotH-(tick/ceiling)*plotH;
    ctx.beginPath();ctx.moveTo(pad.l,y);ctx.lineTo(w-pad.r,y);ctx.strokeStyle=tick===0?'#71829f':'rgba(137,157,190,.2)';ctx.lineWidth=tick===0?1.4:1;ctx.stroke();
    ctx.fillStyle='#aebbd1';ctx.textAlign='right';ctx.fillText(compact(tick),pad.l-10,y);
  }
  const values=points.map(p=>Number(p.total)||0),peak=Math.max(0,...values),peakIndex=values.indexOf(peak);
  points.forEach((point,index)=>{
    const value=values[index],x=pad.l+slot*index+(slot-barW)/2,barH=(value/ceiling)*plotH,y=pad.t+plotH-barH;
    if(value>0){
      const gradient=ctx.createLinearGradient(0,y,0,pad.t+plotH);gradient.addColorStop(0,index===points.length-1?'#ffc857':'#51ddc4');gradient.addColorStop(1,index===points.length-1?'#ff9d66':'#428cf5');
      ctx.fillStyle=gradient;ctx.beginPath();ctx.roundRect(x,y,barW,Math.max(barH,3),[6,6,2,2]);ctx.fill();
      if(slot>=44&&(index===peakIndex||index===points.length-1)){ctx.fillStyle=index===points.length-1?'#ffd47a':'#d5fff7';ctx.font='600 11px Segoe UI, sans-serif';ctx.textAlign='center';ctx.textBaseline='bottom';ctx.fillText(compact(value),x+barW/2,Math.max(y-5,pad.t-4));ctx.font='12px Segoe UI, sans-serif';}
    }
    const [year,month]=point.month.split('-').map(Number),label=new Date(year,month-1,1).toLocaleString('en-IN',{month:'short'}),full=month===1?`${label} '${String(year).slice(-2)}`:label;
    const center=x+barW/2;ctx.fillStyle='#b4c0d5';ctx.textBaseline='middle';
    if(slot<42){ctx.save();ctx.translate(center,h-pad.b+13);ctx.rotate(-Math.PI/4);ctx.textAlign='right';ctx.fillText(full,0,0);ctx.restore();}
    else{ctx.textAlign='center';ctx.fillText(full,center,h-pad.b+17);}
  });
  const rangeLabel=points.length?`${points[0].month} through ${points.at(-1).month}`:'No monthly data';
  const accessible=points.map(p=>`${p.month}: ${fmt(p.total)}`).join('; ');
  canvas.setAttribute('aria-label',`Monthly spending from ${rangeLabel}. ${accessible}`);
  canvas.title=accessible||'No monthly spending data yet';
}
async function loadReports(){
  const [trends,insight]=await Promise.all([api('/expenses/trends'),api('/insights')]);drawChart(trends.monthly||[]);
  $('insight-summary').textContent=insight.summary;
  $('insight-categories').innerHTML=(insight.metrics.categories||[]).map(c=>`<li class="cat-item"><span>${esc(c.category)}</span><strong>${fmt(c.amount)}</strong></li>`).join('')||'<li>No category spend recorded this month.</li>';
  if(insight.summary_source==='calculated')$('insight-summary').title='Calculated summary; AI model unavailable';
}
window.addEventListener('resize',()=>api('/expenses/trends').then(r=>drawChart(r.monthly)).catch(()=>{}));

$('add-form').addEventListener('submit',async e=>{e.preventDefault();const payload={title:$('title').value.trim(),amount:Number($('amount').value),category:$('category').value.trim(),date:$('date').value};try{await api('/expenses',{method:'POST',body:JSON.stringify(payload)});$('add-form').reset();$('date').value=new Date().toISOString().slice(0,10);showToast('Expense added');await refreshAll();}catch(err){showToast(err.message,true);}});
$('filter-btn').addEventListener('click',()=>loadExpenses().catch(e=>showToast(e.message,true)));
$('filter-search').addEventListener('keydown',e=>{if(e.key==='Enter')loadExpenses().catch(err=>showToast(err.message,true));});
$('clear-btn').addEventListener('click',()=>{$('filter-cat').value='';$('filter-search').value='';loadExpenses().catch(e=>showToast(e.message,true));});
$('ai-btn').addEventListener('click',async()=>{const message=$('ai-input').value.trim();if(!message)return;const btn=$('ai-btn');btn.disabled=true;btn.textContent='Thinking…';$('ai-reply').textContent='';try{const result=await api('/assistant/chat',{method:'POST',body:JSON.stringify({message})});$('ai-reply').textContent=result.reply||'Done.';$('ai-actions').textContent=(result.actions||[]).map(a=>a.tool+(a.result.error?' (failed)':'')).join(', ');$('ai-input').value='';if((result.actions||[]).some(a=>a.result.added))await refreshAll();}catch(e){showToast(e.message,true);}finally{btn.disabled=false;btn.textContent='Ask';}});
$('ai-input').addEventListener('keydown',e=>{if(e.key==='Enter')$('ai-btn').click();});

$('export-btn').addEventListener('click',async()=>{try{const response=await fetch('/expenses/export.csv',{credentials:'same-origin'});if(!response.ok)throw new Error((await response.json()).detail||'Export failed');const blob=await response.blob(),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='expenses.csv';a.click();URL.revokeObjectURL(url);}catch(e){showToast(e.message,true);}});
$('csv-file').addEventListener('change',async e=>{const file=e.target.files[0];if(!file)return;try{const result=await api('/expenses/import.csv',{method:'POST',body:await file.text(),headers:{'Content-Type':'text/csv'}});showToast(`Imported ${result.imported} expenses`);await refreshAll();}catch(err){showToast(err.message,true);}finally{e.target.value='';}});
$('receipt-file').addEventListener('change',async e=>{const file=e.target.files[0];if(!file)return;try{const result=await api('/receipts/scan',{method:'POST',body:await file.arrayBuffer(),headers:{'Content-Type':file.type}});$('title').value=result.title;$('amount').value=result.amount||'';$('category').value=result.category;$('date').value=result.date;showToast('Receipt scanned. Review the fields, then add the expense.');$('title').focus();}catch(err){showToast(err.message,true);}finally{e.target.value='';}});

$('assistant-receipt-file').addEventListener('change',async e=>{
  const file=e.target.files[0];if(!file)return;
  const status=$('assistant-file-status');status.textContent=`Analyzing ${file.name}…`;
  try{
    if(!['image/png','image/jpeg'].includes(file.type))throw new Error('Choose a PNG or JPEG receipt image.');
    if(file.size>8*1024*1024)throw new Error('Receipt images must be 8 MB or smaller.');
    const result=await api('/receipts/scan',{method:'POST',body:await file.arrayBuffer(),headers:{'Content-Type':file.type}});
    const draft=normalizeReceiptDraft(result);
    $('assistant-draft-title').value=draft.title;
    $('assistant-draft-amount').value=draft.amount;
    $('assistant-draft-category').value=draft.category;
    $('assistant-draft-date').value=draft.date;
    $('assistant-draft-summary').textContent=`${draft.title} · ${draft.category} · ${draft.amount?fmt(draft.amount):'Amount not detected'} · ${draft.date}`;
    $('assistant-receipt-text').textContent=draft.text||'No text was detected.';
    $('assistant-receipt-note').textContent=Number(draft.amount)>0
      ? `Receipt analyzed. Check the extracted details and correct anything that looks wrong before saving. (${file.name})`
      : `The receipt was read, but a clear total was not found. Enter the amount before saving. (${file.name})`;
    $('assistant-receipt-draft').style.display='block';
    status.textContent='Receipt analyzed. Review the draft below.';
  }catch(err){status.textContent='Could not analyze this file.';showToast(err.message,true);}
  finally{e.target.value='';}
});
$('assistant-save-expense').addEventListener('click',async()=>{
  const payload={title:$('assistant-draft-title').value.trim(),amount:Number($('assistant-draft-amount').value),category:$('assistant-draft-category').value.trim(),date:$('assistant-draft-date').value};
  if(!payload.title||!payload.category||!payload.date||!Number.isFinite(payload.amount)||payload.amount<=0){showToast('Review the title, amount, category, and date first.',true);return;}
  const button=$('assistant-save-expense');button.disabled=true;button.textContent='Saving…';
  try{await api('/expenses',{method:'POST',body:JSON.stringify(payload)});$('assistant-receipt-draft').style.display='none';$('assistant-file-status').textContent='Expense saved. Attach another receipt whenever you’re ready.';showToast('Receipt expense saved');await refreshAll();}
  catch(err){showToast(err.message,true);}
  finally{button.disabled=false;button.textContent='Save expense';}
});
$('assistant-discard-draft').addEventListener('click',()=>{$('assistant-receipt-draft').style.display='none';$('assistant-file-status').textContent='Draft discarded. Attach another receipt to analyze it.';});

$('login-btn').addEventListener('click',()=>account('login'));
$('register-btn').addEventListener('click',()=>account('register'));
$('password-input').addEventListener('keydown',e=>{if(e.key==='Enter')account('login');});
$('logout-btn').addEventListener('click',logout);
api('/auth/me').then(identity=>{currentUser=identity.username;enterApp();}).catch(()=>{});
