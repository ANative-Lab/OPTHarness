/* Research UI: dependency-free, real records only. Execution stays in workspace.js. */
const numberOrNull = v => typeof v === 'number' && Number.isFinite(v) ? v : null;
const signed = (v, digits=2) => numberOrNull(v) === null ? '—' : `${v>0?'+':''}${v.toFixed(digits)}`;
const tone = v => v > 0 ? 'positive' : v < 0 ? 'negative' : 'neutral';
const runURL = id => '/?run=' + encodeURIComponent(id);
const runLink = id => `<a class="run-link" href="${runURL(id)}" translate="no">${esc(id)}</a>`;
const dateLabel = value => {
  if (!value) return '未记录';
  const date = new Date(typeof value === 'number' ? value*1000 : value);
  return Number.isNaN(date.getTime()) ? String(value) : new Intl.DateTimeFormat('zh-CN',{dateStyle:'medium',timeStyle:'short'}).format(date);
};
let currentView='dashboard', detailData=null, routeReady=false;
let chatAbort=null, activeConversation=null;
const HISTORY_KEY='optharness.research.conversations.v1';
let conversations=[];
try {
  const stored=JSON.parse(localStorage.getItem(HISTORY_KEY)||'[]');
  if(Array.isArray(stored)) conversations=stored.filter(c=>c&&typeof c.id==='string'&&Array.isArray(c.messages)).slice(0,12);
} catch { /* Private browsing and damaged storage still allow a working session. */ }

function setURL(params, replace=false) {
  const url=new URL(location.href);
  url.search='';
  url.hash='';
  for(const [key,value] of Object.entries(params)) if(value!=null&&value!=='')url.searchParams.set(key,value);
  if(url.href!==location.href) history[replace?'replaceState':'pushState']({},'',url);
}

function switchView(name, update=true) {
  if(!['dashboard','experiments','create','detail','assistant'].includes(name)) name='dashboard';
  const changed=name!==currentView;
  currentView=name;
  document.body.dataset.view=name;
  for(const id of ['dashboard','experiments','create','detail','assistant']) $(id).hidden=id!==name;
  $('detailPanel').hidden=name!=='detail';
  for(const el of document.querySelectorAll('.nav [aria-current]')) el.removeAttribute('aria-current');
  const nav=name==='assistant'?$('assistantNav'):name==='experiments'?$('monitorNav'):name==='dashboard'?document.querySelector(`[data-mode="${mode}"]`):null;
  nav?.setAttribute('aria-current','page');
  if(update&&name!=='detail')setURL(name==='dashboard'?{view:name,mode,benchmark:$('benchFilter').value,model:$('modelFilter').value,protocol:$('protocolFilter').value,algorithm:$('algoFilter').value,sort:$('sortFilter').value}:{view:name});
  if(name==='assistant')renderChat();
  if(changed)window.scrollTo(0,0);
  document.title=`${({dashboard:mode==='full'?'Full Leaderboard':'Pilot Leaderboard',experiments:'实验记录',create:'新建比较',detail:'实验详情',assistant:'智能分析'})[name]} · OPTHarness`;
}

function monitorComparator(a,b) {
  const sort=$('monitorSort').value;
  if(sort==='status')return priority(a)-priority(b)||b.created_at.localeCompare(a.created_at);
  if(sort==='gain'||sort==='regression') {
    const av=numberOrNull(a.result?.delta),bv=numberOrNull(b.result?.delta);
    if(av===null||bv===null)return av===bv?0:av===null?1:-1;
    return sort==='gain'?bv-av:av-bv;
  }
  return b.created_at.localeCompare(a.created_at);
}

function renderOverview() {
  const available=experiments.filter(sameScope), count=boardRows.reduce((n,r)=>n+r.run_count,0);
  const best=boardRows.length?Math.max(...boardRows.map(r=>r.optimized_mean)):null;
  $('researchOverview').innerHTML=[
    ['已载入实验',integer(available.length),'当前模式、Benchmark 与模型'],
    ['有效比较',integer(count),'当前冻结协议内的完整运行'],
    ['最高 Test 得分',pct(best),boardRows[0]?.metric||'等待有效结果'],
    ['运行 / 排队',integer(available.filter(r=>['running','pending'].includes(r.status)).length),'后台执行进度持续更新'],
  ].map(([label,value,note])=>`<div><span>${esc(label)}</span><strong>${esc(value)}</strong><small>${esc(note)}</small></div>`).join('');
}

// Existing refresh logic is authoritative; add presentation after its successful read.
const originalRefreshBoard=refreshBoard;
refreshBoard=async function(){await originalRefreshBoard();renderOverview()};

function metadataCell(label,value) {
  return `<div><dt>${esc(label)}</dt><dd>${esc(value??'未记录')}</dd></div>`;
}
function metricCard(label,value,note,kind='') {
  return `<div class="result-metric ${kind}"><span>${esc(label)}</span><strong>${esc(value)}</strong><small>${esc(note)}</small></div>`;
}
function tableWrap(head, rows, label) {
  return `<div class="scroll" tabindex="0" role="region" aria-label="${esc(label)}"><table><thead><tr>${head.map(h=>`<th scope="col">${esc(h)}</th>`).join('')}</tr></thead><tbody>${rows||`<tr><td colspan="${head.length}" class="empty">暂无记录</td></tr>`}</tbody></table></div>`;
}
function traceChart(trajectory) {
  const first=trajectory.find(t=>t.event==='selection_baseline');
  const split=first?.split||'未注明选择集';
  const points=[];
  let retained=numberOrNull(first?.score);
  for(const t of trajectory) {
    let value=null;
    if(t.event==='selection_baseline')value=numberOrNull(t.score);
    else if(numberOrNull(t.dev_score)!==null && split==='dev')value=t.dev_score;
    else if(t.event==='final_selection')value=numberOrNull(t.selection_score);
    else if((t.selection_split||t.split)===split)value=numberOrNull(t.score);
    if(value===null)continue;
    if(t.accepted===true||t.event==='final_selection')retained=value;
    points.push({value,retained,label:t.event==='selection_baseline'?'初始':t.event==='final_selection'?'最终':`轮 ${t.round??'—'}`,index:t.index});
  }
  if(points.length<2)return '<p class="empty">没有足够的同一选择集分数来绘制过程图。可查看下方优化事件与原始 Trace。</p>';
  const w=760,h=220,left=50,top=18,bottom=180,right=730;
  const x=i=>left+i*(right-left)/(points.length-1),y=v=>bottom-v*(bottom-top);
  const path=key=>points.filter(p=>p[key]!=null).map((p,i)=>`${i?'L':'M'}${x(points.indexOf(p)).toFixed(1)},${y(p[key]).toFixed(1)}`).join(' ');
  return `<div class="plot-legend"><span><i class="legend-candidate"></i>候选分数</span><span><i class="legend-selected"></i>保留分数</span><small>${esc(split)} · 非最终 Test</small></div><svg class="trajectory-chart" viewBox="0 0 ${w} ${h}" role="img" aria-label="${esc(split)} 候选与保留分数变化，详细值见优化事件表"><title>选择集分数，非最终 Test 成绩</title>${[0,.25,.5,.75,1].map(v=>`<line x1="${left}" y1="${y(v)}" x2="${right}" y2="${y(v)}" class="chart-grid"/><text x="40" y="${y(v)+4}" text-anchor="end">${100*v}%</text>`).join('')}<path d="${path('value')}" class="candidate-line"/><path d="${path('retained')}" class="selected-line"/>${points.map((p,i)=>`<circle cx="${x(i)}" cy="${y(p.value)}" r="4" class="candidate-dot"><title>${esc(p.label)}：${pct(p.value)}；保留 ${pct(p.retained)}</title></circle>${i===0||i===points.length-1||points.length<12?`<text x="${x(i)}" y="204" text-anchor="middle">${esc(p.label)}</text>`:''}`).join('')}</svg>`;
}

function detailHTML(x,a) {
  const z=x.result||{},m=a.metrics.find(r=>r.primary)||{metric:x.config?.evaluation_protocol?.dataset?.metric,baseline:a.baseline_summary?.complete?a.baseline_summary.score:null},c=a.comparison||{},cfg=a.config;
  const runState=status(x), testCount=a.split_counts.test??cfg.test_samples;
  const metricsRows=a.metrics.map(r=>`<tr><td><b>${esc(r.metric)}</b>${r.primary?'<small>主指标</small>':''}</td><td>${pct(r.baseline)}</td><td>${pct(r.optimized)}</td><td class="${tone(r.delta)}">${signed(r.delta_pp)} pp</td><td>${r.relative_percent==null?'不可计算':signed(r.relative_percent)+'%'}</td></tr>`).join('');
  const traceRows=a.trajectory.map(t=>`<tr><td>${esc(t.round??'—')}</td><td><b>${esc(({selection_baseline:'初始选择集评测',final_selection:'最终候选选择',scored_history_search:'历史评分驱动搜索',fast_skill_patch:'技能补丁',slow_guidance:'反思与指导',pareto_reflection:'Pareto 反思候选',crossover_mutation:'交叉与变异',population_initialization:'初始种群',memory_induction:'Train 经验提炼与 Dev 选择',resource_audit:'资源变更与缓存审计',optimization_allowance:'优化预算记录'})[t.event]||t.event)}</b><small>Trace [${t.index}]</small></td><td>${pct(t.dev_score??t.selection_score??t.score)}</td><td>${pct(t.incumbent_score)}</td><td>${t.accepted===true?'<span class="status completed">已采用</span>':t.accepted===false?'<span class="status pending">未采用</span>':'—'}</td><td>${t.candidate_prompt||t.candidate_skill||t.candidate_memory||t.reflection||t.guidance?`<details class="inline-details"><summary>查看变化</summary><p>${esc(t.candidate_prompt||t.candidate_skill||t.candidate_memory||t.reflection||t.guidance)}</p>${t.text_truncated?'<small>文本节选；完整内容见原始 Trace。</small>':''}</details>`:'—'}</td></tr>`).join('');
  const phaseRows=Object.entries(a.phase_counts).map(([key,v])=>`<tr><td>${esc(key)}</td><td>${integer(v.total)}</td><td>${integer(v.success)}</td><td class="${v.failed?'negative':''}">${integer(v.failed)}</td></tr>`).join('');
  const examples=a.pair_examples.map(p=>`<tr><td><code>${esc(p.sample_id)}</code></td><td>${pct(p.baseline)}</td><td>${pct(p.optimized)}</td><td class="${tone(p.delta)}">${signed(100*p.delta)} pp</td><td><details class="inline-details"><summary>前后回答</summary><b>Baseline</b><p>${esc(p.baseline_answer)}</p><b>Optimized</b><p>${esc(p.optimized_answer)}</p></details></td></tr>`).join('');
  const rawBlocks=[['detailConfig','完整配置与实际任务 ID'],['detailMetrics','Benchmark 指标与评测协议'],['detailDiff','Snapshot Diff'],['detailSnapshots','Snapshot Before / After'],['detailTrace','Optimizer Trace'],['detailPhases','各阶段成功 / 失败任务数'],['detailPredictions','预测记录预览（最多 100 条）'],['detailUsage','Token / 请求累计记录'],['detailEvents','最近事件']];
  return `<nav class="detail-sections" aria-label="实验详情章节"><a href="#experimentOverview">概览</a><a href="#performance">性能对比</a><a href="#optimization">优化过程</a><a href="#diagnostics">实验诊断</a><a href="#rawRecords">原始记录</a></nav>
  <section id="experimentOverview" class="band detail-section"><div class="section-heading"><h2>${esc(a.algorithm.toUpperCase())} <span class="muted">/</span> ${esc(a.benchmark.toUpperCase())}</h2><span class="status ${esc(x.status)}">${esc(runState)}</span></div><dl class="experiment-meta">${metadataCell('评测模式',a.mode==='full'?'Full · 标准规模':'Pilot')}<div><dt>Target / Worker</dt><dd>${modelIcon(a.model)}${esc(a.model)} / ${cfg.worker_model&&cfg.worker_model!==a.model?modelIcon(cfg.worker_model):''}${esc(cfg.worker_model||'未记录')}</dd></div>${metadataCell('创建时间',dateLabel(a.created_at))}${metadataCell('Train / Dev / Test',['train','dev','test'].map(k=>a.split_counts[k]??cfg[k+'_samples']??'—').join(' / '))}${metadataCell('优化轮数 / 调用上限',`${cfg.optimization_rounds??'—'} / ${cfg.max_optimizer_calls??'未记录'}`)}${metadataCell('随机种子 / 适配器',`${cfg.seed??'—'} / ${cfg.algorithm_adapter_version||'历史版本'}`)}</dl><p class="protocol-caption">冻结协议 <code>${esc(a.protocol_key)}</code> · ${esc(stage(x))} · ${integer(x.completed_tasks)} / ${integer(x.total_tasks)} 任务</p></section>
  <section id="performance" class="band detail-section"><div class="section-heading"><div><h2>性能对比</h2><p class="muted">同一留出 Test · ${esc(m.metric||'指标缺失')} · ${esc(testCount??'—')} 个样本</p></div><span class="subtle-badge">${a.validation_errors.length?'结果需核查':a.metrics.length?'实测结果':'待完成'}</span></div>
  <div class="result-metrics">${metricCard('Baseline',pct(m.baseline),'优化前')}${metricCard('Optimized',pct(m.optimized),'优化后')}${metricCard('绝对变化',signed(m.delta_pp)+' pp','百分点，非相对百分比',tone(m.delta))}${metricCard('相对变化',m.relative_percent==null?'不可计算':signed(m.relative_percent)+'%',m.baseline===0?'基线为 0，比例未定义':'相对于 Baseline',tone(m.delta))}</div>
  <div class="comparison-bars">${[['Baseline',m.baseline],['Optimized',m.optimized]].map(([label,value])=>`<div><span>${label}</span><div class="score-track"><i class="${label==='Optimized'?'optimized':''}" style="width:${Math.max(0,Math.min(100,(value||0)*100))}%"></i></div><strong>${pct(value)}</strong></div>`).join('')}<small>统一量程 0–100%；表格保留全部指标。</small></div>${tableWrap(['指标','Baseline','Optimized','绝对变化','相对变化'],metricsRows,'优化前后完整指标表')}${optimizationSummary(z.run_id?z:null)}</section>
  <section id="optimization" class="band detail-section"><div class="section-heading"><div><h2>优化过程</h2><p class="muted">${a.trajectory_total} 条事件 · ${a.snapshot_changed===true?'最终 Agent 已改变':a.snapshot_changed===false?'最终保留原始 Agent':'缺少快照证据'}</p></div><span class="subtle-badge">候选按 Train / Dev 选择</span></div>${optimizationSummary(z)}${traceChart(a.trajectory)}${tableWrap(['轮次','优化事件','选择集分数','此前保留分数','候选决定','变化内容'],traceRows,'优化事件与候选选择')}${a.trajectory_truncated?'<p class="warn">过程表为前 120 条事件；全部事件在原始记录中。</p>':''}<p class="evidence-note">${esc(a.causal_note)}</p></section>
  <section id="diagnostics" class="band detail-section"><div class="section-heading"><div><h2>实验诊断</h2><p class="muted">配对 Test 变化与运行健康分开呈现。</p></div></div><div class="diagnostic-counts">${metricCard('任务改善',c.improved_tasks??'—','最终 Test 配对','positive')}${metricCard('任务退化',c.regressed_tasks??'—','最终 Test 配对','negative')}${metricCard('任务持平',c.tied_tasks??'—','最终 Test 配对')}</div>${a.error?`<p class="warn">运行异常：${esc(a.error)}</p>`:''}${a.warnings.map(w=>`<p class="diagnostic-warning">${esc(w)}</p>`).join('')}<p class="muted">${esc(c.test_sampling||'未记录 Test 采样方式')}。执行成功不等于答案正确；答案得分见性能指标。</p>${a.pair_examples.length?`<h3>改善 / 退化任务示例</h3><p class="muted">各最多 6 条，回答为节选；完整预测见原始记录。</p>${tableWrap(['任务 ID','前','后','变化','回答'],examples,'配对任务变化示例')}`:''}<details><summary>各阶段执行成功与失败</summary>${tableWrap(['阶段','记录数','执行成功','失败 / 空回答'],phaseRows,'各阶段运行健康')}</details></section>
  <section id="rawRecords" class="band detail-section"><div class="section-heading"><div><h2>原始记录</h2><p class="muted">按需展开配置、快照、执行轨迹和日志。完整 JSON 包含全部原始数据。</p></div><a class="button-link secondary" href="/api/experiments/${encodeURIComponent(a.run_id)}" target="_blank" rel="noopener">打开完整 JSON</a></div>${rawBlocks.map(([id,title])=>`<details data-raw="${id}"><summary>${title}</summary><pre id="${id}" class="trace" tabindex="0" role="region" aria-label="${title}"></pre></details>`).join('')}</section>`;
}

function rawDetailValue(id,x,a) {
  const z=x.result||{},cp=x.checkpoint||{};
  const values={detailConfig:{config:x.config,splits:x.config?.evaluation_protocol?.splits||z.splits},detailMetrics:{primary:z.metric,definition:z.metric_schema,baseline_metrics:z.baseline?.metrics,optimized_metrics:z.optimized?.metrics,delta_percentage_points:z.delta_percentage_points,relative_improvement:z.relative_improvement,paired_test_comparison:z.comparison,algorithm:z.algorithm_manifest},detailDiff:x.snapshot_diff||(a.snapshot_changed===false?'Snapshot 相同，最终保留原始 Agent。':'缺少完整前后快照。'),detailSnapshots:{before:z.snapshot_before||cp.before,after:z.snapshot_after||cp.after},detailTrace:z.optimizer_trajectory||cp.trajectory||[],detailPhases:a.phase_counts,detailPredictions:{records_limited:x.records_limited,stored_attempts:x.predictions||[],full_records_url:a.source_url},detailUsage:x.usage_summary,detailEvents:x.events||[]};
  return typeof values[id]==='string'?values[id]:JSON.stringify(values[id],null,2);
}

async function showDetail(id,navigate=true) {
  if(!id)return;
  if(!navigate&&(currentView!=='detail'||(detailData?.a.run_id===id&&['completed','full_completed','cancelled','failed','stopped'].includes(detailData.x.status))))return;
  selectedRun=id;
  const request=++detailRequest;
  if(navigate){switchView('detail',false);setURL({run:id});$('detailRun').textContent=id;$('detailTitle').textContent='实验详情';$('rawRunLink').href='/api/experiments/'+encodeURIComponent(id);$('analyzeRun').disabled=true;$('detailError').hidden=true;$('detailBody').innerHTML='<div class="loading-panel" role="status">正在读取实验配置、指标与优化轨迹…</div>';window.scrollTo(0,0)}
  $('detailBody').setAttribute('aria-busy','true');
  try {
    const [x,a]=await Promise.all([get('/api/experiments/'+encodeURIComponent(id)+'?compact=true'),get('/api/experiments/'+encodeURIComponent(id)+'/analysis')]);
    if(request!==detailRequest||selectedRun!==id||currentView!=='detail')return;
    const open=new Set([...$('detailBody').querySelectorAll('details[open][data-raw]')].map(e=>e.dataset.raw));
    const rawScroll=Object.fromEntries([...$('detailBody').querySelectorAll('.trace[id]')].map(el=>[el.id,[el.scrollTop,el.scrollLeft]]));
    const focusedRaw=document.activeElement?.closest('[data-raw]')?.dataset.raw;
    const position=window.scrollY;
    detailData={x,a};
    $('detailRun').textContent=id;
    $('detailTitle').textContent=`${a.benchmark.toUpperCase()} 实验详情`;
    $('rawRunLink').href=a.source_url;
    $('analyzeRun').disabled=false;
    $('detailBody').innerHTML=detailHTML(x,a);
    for(const el of $('detailBody').querySelectorAll('[data-raw]')) {
      const populate=()=>{if(el.open)$(el.dataset.raw).textContent=rawDetailValue(el.dataset.raw,x,a)};
      el.addEventListener('toggle',populate);
      if(open.has(el.dataset.raw)){el.open=true;populate()}
      if(rawScroll[el.dataset.raw]){const pre=$(el.dataset.raw);[pre.scrollTop,pre.scrollLeft]=rawScroll[el.dataset.raw]}
      if(!navigate&&focusedRaw===el.dataset.raw)el.querySelector('summary').focus({preventScroll:true});
    }
    $('detailError').hidden=true;
    if(!navigate)window.scrollTo(0,position);
  } catch(error) {
    if(request!==detailRequest)return;
    detailData=null;
    $('analyzeRun').disabled=true;
    $('detailBody').innerHTML='';
    $('detailError').hidden=false;
    $('detailError').className='warn';
    $('detailError').innerHTML=`<h2>无法加载实验</h2><p>${esc(error.message)}</p><p>检查完整实验 ID，或返回实验记录搜索。</p><button class="secondary" id="retryDetail">重新加载</button>`;
    $('retryDetail').onclick=()=>showDetail(id);
  } finally {if(request===detailRequest)$('detailBody').setAttribute('aria-busy','false')}
}

/* A deliberately small Markdown subset. Raw HTML is escaped, links are allowlisted. */
function inlineMarkdown(text) {
  const tokens=[];
  const token=html=>{tokens.push(html);return `\u0001${tokens.length-1}\u0002`};
  let value=String(text).replace(/\u0001|\u0002/g,'');
  value=value.replace(/`([^`]+)`/g,(_,s)=>token(`<code>${esc(s)}</code>`));
  value=value.replace(/\[([^\]]+)\]\(([^\s)]+)\)/g,(_,label,url)=>{
    let allowed=false;
    try {const u=new URL(url,location.origin);allowed=(u.origin===location.origin&&(u.pathname==='/'||/^\/api\/experiments\/exp_[A-Za-z0-9_]+$/.test(u.pathname)))||u.protocol==='https:'}catch{}
    return token(allowed?`<a href="${esc(url)}"${url.startsWith('https:')?' target="_blank" rel="noopener noreferrer"':''}>${esc(label)}</a>`:esc(label));
  });
  value=value.replace(/\bexp_[A-Za-z0-9_]+/g,id=>token(runLink(id)));
  value=esc(value).replace(/\*\*([^*]+)\*\*/g,'<strong>$1</strong>').replace(/(?<!\*)\*([^*]+)\*(?!\*)/g,'<em>$1</em>');
  return value.replace(/\u0001(\d+)\u0002/g,(_,i)=>tokens[Number(i)]||'');
}
function markdown(text) {
  const lines=String(text||'').replace(/\r/g,'').split('\n'),html=[];
  for(let i=0;i<lines.length;i++) {
    const line=lines[i];
    if(!line.trim())continue;
    if(/^```/.test(line)) {const code=[];while(++i<lines.length&&!/^```/.test(lines[i]))code.push(lines[i]);html.push(`<pre class="trace" tabindex="0">${esc(code.join('\n'))}</pre>`);continue}
    if(/^\s*\|/.test(line)) {
      const rows=[];while(i<lines.length&&(/^\s*\|/.test(lines[i])||!lines[i].trim())) {if(lines[i].trim())rows.push(lines[i]);i++}i--;
      const cells=r=>r.trim().replace(/^\||\|$/g,'').split('|').map(c=>c.trim());
      const header=cells(rows[0]);const body=rows.slice(1).filter(r=>!cells(r).every(c=>/^:?-{2,}:?$/.test(c)));
      html.push(`<div class="scroll markdown-table" tabindex="0" role="region" aria-label="分析结果表格"><table><thead><tr>${header.map(c=>`<th scope="col">${inlineMarkdown(c)}</th>`).join('')}</tr></thead><tbody>${body.map(r=>'<tr>'+cells(r).map(c=>`<td>${inlineMarkdown(c)}</td>`).join('')+'</tr>').join('')}</tbody></table></div>`);continue;
    }
    const heading=line.match(/^(#{1,6})\s+(.*)/);
    if(heading){const level=Math.min(heading[1].length+1,6);html.push(`<h${level}>${inlineMarkdown(heading[2])}</h${level}>`);continue}
    if(/^>\s?/.test(line)){html.push(`<blockquote>${inlineMarkdown(line.replace(/^>\s?/,''))}</blockquote>`);continue}
    if(/^\s*(?:[-*]|\d+\.)\s/.test(line)) {
      const ordered=/^\s*\d+\./.test(line),tag=ordered?'ol':'ul',items=[];
      while(i<lines.length&&/^\s*(?:[-*]|\d+\.)\s/.test(lines[i])){items.push(`<li>${inlineMarkdown(lines[i].replace(/^\s*(?:[-*]|\d+\.)\s+/,''))}</li>`);i++}i--;
      html.push(`<${tag}>${items.join('')}</${tag}>`);continue;
    }
    if(/^---+$/.test(line.trim())){html.push('<hr>');continue}
    html.push(`<p>${inlineMarkdown(line)}</p>`);
  }
  return html.join('');
}

function persistChat() {
  conversations=conversations.slice(0,12);
  try{localStorage.setItem(HISTORY_KEY,JSON.stringify(conversations))}catch{$('chatStatus').textContent='浏览器存储不可用，本次对话仅保留在当前页面。'}
}
function newConversation() {
  if(chatAbort)return;
  const c={id:crypto.randomUUID?crypto.randomUUID():String(Date.now()),title:'新的实验分析',messages:[],context:{},updated_at:Date.now()};
  conversations.unshift(c);activeConversation=c.id;persistChat();renderChat();
}
function conversation() {
  let c=conversations.find(c=>c.id===activeConversation);
  if(!c){c=conversations[0];if(c)activeConversation=c.id}
  return c;
}
const prompts=[
  ['单实验解读','分析实验 exp_20261109_211806_873d7aaa，包括配置、算法、优化前后变化、优化过程和结论。'],
  ['Benchmark 排名','哪一种 RSI 算法在 GSM8K Benchmark 上表现最好？'],
  ['算法对比','SkillOpt 和 GEPA 在相同 Benchmark 和配置下的性能差异是什么？'],
  ['定位退化','哪些实验出现了优化后性能退化？'],
  ['评估稳定性','哪些算法的性能提升比较稳定？'],
  ['近期研究小结','帮我总结最近完成的 10 次实验结果。'],
];
function sourcesHTML(sources) {
  if(!sources?.length)return '';
  return `<div class="source-links">${sources.map(s=>`<a href="${runURL(s.run_id)}" title="${esc(s.run_id)}"><span>${esc(s.benchmark||'实验')}</span><code>${esc(s.run_id.slice(-8))}</code></a>`).join('')}</div>`;
}
function assistantMessage(m,i) {
  const raw=m.engine==='llm'?`<details class="fact-disclosure"><summary>核对程序计算与数据依据</summary><div class="markdown-body">${markdown(m.facts)}</div></details>`:'';
  return `<article class="chat-message assistant-message"><div class="message-label"><span class="assistant-avatar" aria-hidden="true">${m.engine==='llm'?modelIcon(m.model)||'R':'R'}</span><strong>研究助手</strong><span class="message-engine">${m.engine==='llm'?'实验分析':'程序数据报告'}</span><button class="text-button copy-answer" data-message="${i}" aria-label="复制分析回答">复制</button></div>${m.notice?`<p class="message-notice ${m.model_status==='error'?'negative':''}">${esc(m.notice)}</p>`:''}<div class="markdown-body">${markdown(m.content)}</div>${raw}${m.sources?.length?`<details class="source-disclosure"><summary>关联实验 · ${m.sources.length} 条真实记录</summary>${sourcesHTML(m.sources)}</details>`:''}${m.draft?`<button class="secondary apply-chat-draft" data-message="${i}">应用配置草案</button>`:''}</article>`;
}
function renderChat() {
  const c=conversation();
  $('conversationList').innerHTML=conversations.map(item=>`<button class="conversation-button ${item.id===activeConversation?'selected':''}" data-conversation="${esc(item.id)}" ${chatAbort?'disabled':''}><span>${esc(item.title)}</span><small>${esc(dateLabel(item.updated_at/1000))}</small></button>`).join('');
  for(const b of $('conversationList').querySelectorAll('button'))b.onclick=()=>{activeConversation=b.dataset.conversation;renderChat()};
  $('chatMessages').innerHTML=c?.messages.length?c.messages.map((m,i)=>m.role==='user'?`<article class="chat-message user-message"><div class="message-label"><strong>你</strong></div><div>${inlineMarkdown(m.content).replace(/\n/g,'<br>')}</div></article>`:assistantMessage(m,i)).join(''):`<div class="assistant-welcome"><div class="welcome-symbol" aria-hidden="true"><svg viewBox="0 0 40 40"><path d="M6 8h28v21H18L8 35V8M14 15h13M14 21h8"/></svg></div><h2>从问题出发，回到实验事实</h2><p>选择一个研究问题，或粘贴实验 ID。助手会检索真实记录、核对可比条件，再整理分析。</p><div class="prompt-grid">${prompts.map(([title,q],i)=>`<button class="prompt-card" data-prompt="${i}"><strong>${esc(title)}</strong><span>${esc(q)}</span></button>`).join('')}</div><div class="evidence-principles"><span>真实记录检索</span><span>程序计算指标</span><span>证据约束解释</span></div></div>`;
  for(const b of $('chatMessages').querySelectorAll('[data-prompt]'))b.onclick=()=>{$('chatInput').value=prompts[+b.dataset.prompt][1];$('chatInput').focus()};
  for(const b of $('chatMessages').querySelectorAll('.copy-answer'))b.onclick=async()=>{try{await navigator.clipboard.writeText(c.messages[+b.dataset.message].content);b.textContent='已复制'}catch{b.textContent='请选中文本复制'}};
  for(const b of $('chatMessages').querySelectorAll('.apply-chat-draft'))b.onclick=()=>{draft=c.messages[+b.dataset.message].draft;applyDraft()};
  const ids=c?.context?.run_ids||[];
  const scope=[...(c?.context?.benchmarks||[]),...(c?.context?.algorithms||[]),...(c?.context?.modes||[])];
  $('chatContext').hidden=!ids.length&&!scope.length;
  $('chatContext').innerHTML=`<span>追问范围</span>${ids.map(runLink).join(' ')}${scope.map(esc).join(' / ')}<button type="button" class="text-button" id="resetChatContext">清除范围</button>`;
  if($('resetChatContext'))$('resetChatContext').onclick=()=>{c.context={};persistChat();renderChat()};
  if(chatAbort)appendPending();
}
function appendPending() {
  if($('pendingMessage'))return;
  $('chatMessages').insertAdjacentHTML('beforeend','<article class="chat-message assistant-message" id="pendingMessage"><div class="message-label"><span class="assistant-avatar" aria-hidden="true">R</span><strong>研究助手</strong></div><p id="pendingStatus" role="status">正在连接分析服务…</p><div id="pendingSources"></div></article>');
}
function scrollChat() {
  const log=$('chatMessages');log.scrollTop=log.scrollHeight;
}
function setChatBusy(busy) {
  $('sendQuery').disabled=busy;$('stopQuery').hidden=!busy;
  $('newConversation').disabled=busy;$('clearConversations').disabled=busy;
  $('useLLM').disabled=busy;
  for(const b of document.querySelectorAll('.conversation-button'))b.disabled=busy;
  $('chatInput').readOnly=busy;
}
function openAssistant(question='',runId=null) {
  switchView('assistant');
  if(!conversation())newConversation();
  if(runId){conversation().context={run_ids:[runId]};persistChat();renderChat()}
  if(question)$('chatInput').value=question;
  $('chatInput').focus();
}
function analyzeSelected(){if(selectedRun)openAssistant(`请分析实验 ${selectedRun}：配置、算法、优化前后性能、优化过程、退化诊断及有证据支持的结论。`,selectedRun)}

async function sendQuestion(event) {
  event?.preventDefault();
  if(chatAbort)return;
  const question=$('chatInput').value.trim();if(!question)return;
  if(!conversation())newConversation();
  const c=conversation(),past=c.messages.slice(-10).map(m=>({role:m.role,content:m.content.slice(0,12000)}));
  c.messages.push({role:'user',content:question});
  if(c.messages.length===1)c.title=question.slice(0,42);
  c.updated_at=Date.now();
  persistChat();
  chatAbort=new AbortController();setChatBusy(true);renderChat();scrollChat();
  $('chatInput').value='';
  $('chatStatus').textContent='正在检索真实实验数据…';
  let received=false;
  try {
    const response=await fetch('/api/query/stream',{method:'POST',headers:{'Content-Type':'application/json'},signal:chatAbort.signal,body:JSON.stringify({question,history:past,context:c.context||{},use_llm:$('useLLM').checked})});
    if(!response.ok){let message=await response.text();try{message=JSON.parse(message).detail||message}catch{}throw Error(message)}
    const reader=response.body.getReader(),decoder=new TextDecoder();let buffer='';
    const consume=frame=>{
      const name=frame.split('\n').find(s=>s.startsWith('event:'))?.slice(6).trim();
      const content=frame.split('\n').filter(s=>s.startsWith('data:')).map(s=>s.slice(5).trim()).join('\n');
      if(!content)return;
      const data=JSON.parse(content);
      if(name==='status'){if($('pendingStatus'))$('pendingStatus').textContent=data.message;$('chatStatus').textContent=data.message}
      if(name==='evidence'&&$('pendingSources')){$('pendingSources').innerHTML=`<p class="muted">已定位 ${data.sources.length} 条关联记录${data.coverage?'，'+data.coverage.protocol_groups+' 个独立比较组':''}。</p>${sourcesHTML(data.sources.slice(0,6))}`}
      if(name==='error')throw Error(data.message);
      if(name==='result') {
        received=true;
        c.context=data.context||{};
        c.messages.push({role:'assistant',content:data.answer,facts:data.facts||'',engine:data.engine,model:data.model,model_status:data.model_status,notice:data.notice,sources:data.sources||[],draft:data.draft});
        c.messages=c.messages.slice(-30);persistChat();
      }
    };
    while(true){const {value,done}=await reader.read();buffer+=decoder.decode(value||new Uint8Array(),{stream:!done});let end;while((end=buffer.indexOf('\n\n'))!==-1){consume(buffer.slice(0,end));buffer=buffer.slice(end+2)}if(done){if(buffer.trim())consume(buffer);break}}
    if(!received)throw Error('连接已结束，但未收到完整报告。请重试。');
    $('chatStatus').textContent='分析完成 · 可继续追问';
  } catch(error) {
    if(!received)c.messages.push({role:'assistant',content:error.name==='AbortError'?'已停止接收回答。已发出的模型请求可能仍在服务端完成；实验记录未修改。':`查询失败：${error.message}\n\n可重新发送问题；实验记录未修改。`,engine:'data',model_status:'error',notice:'本次没有生成有效的 LLM 分析。'});
    persistChat();$('chatStatus').textContent=error.name==='AbortError'?'已停止接收':'查询失败，可重试';
  } finally {chatAbort=null;setChatBusy(false);renderChat();scrollChat()}
}

async function routeFromURL() {
  const params=new URLSearchParams(location.search),id=params.get('run');
  if(id){await showDetail(id);return}
  if(params.get('mode')==='pilot'||params.get('mode')==='full')mode=params.get('mode');
  for(const [key,control] of [['benchmark','benchFilter'],['model','modelFilter'],['algorithm','algoFilter'],['sort','sortFilter']]) {
    const v=params.get(key);if(v&&[...$(control).options].some(o=>o.value===v))$(control).value=v;
  }
  await refreshBoard();
  if(params.get('protocol')&&[...$('protocolFilter').options].some(o=>o.value===params.get('protocol'))){$('protocolFilter').value=params.get('protocol');await refreshBoard()}
  switchView(params.get('view')||'dashboard',false);
  document.querySelectorAll('[data-mode]').forEach(b=>b.classList.toggle('active',b.dataset.mode===mode));
}

document.addEventListener('click',event=>{
  const anchor=event.target.closest('a');if(!anchor||event.defaultPrevented||event.ctrlKey||event.metaKey||event.shiftKey||event.altKey||event.button>0||anchor.target==='_blank')return;
  const href=anchor.getAttribute('href');if(!href?.startsWith('/?'))return;
  event.preventDefault();history.pushState({},'',href);routeFromURL();window.scrollTo(0,0);
});
window.addEventListener('popstate',()=>{
  const id=new URLSearchParams(location.search).get('run');
  if(currentView==='detail'&&detailData?.a.run_id===id&&location.hash)return;
  routeFromURL();
});
$('runLookup').onsubmit=event=>{event.preventDefault();const id=$('lookupId').value.trim();if(id)showDetail(id)};
$('newConversation').onclick=newConversation;
$('clearConversations').onclick=()=>{if(chatAbort||!confirm('清除当前浏览器中保存的全部分析对话？实验记录不会改变。'))return;conversations=[];activeConversation=null;persistChat();renderChat()};
$('chatForm').onsubmit=sendQuestion;
$('stopQuery').onclick=()=>chatAbort?.abort();
$('chatInput').onkeydown=event=>{if(event.key==='Enter'&&!event.shiftKey&&!event.isComposing){event.preventDefault();$('chatForm').requestSubmit()}};
for(const id of ['benchFilter','modelFilter','protocolFilter','algoFilter','sortFilter'])$(id).addEventListener('change',()=>{if(routeReady&&currentView==='dashboard')setURL({view:'dashboard',mode,benchmark:$('benchFilter').value,model:$('modelFilter').value,protocol:$('protocolFilter').value,algorithm:$('algoFilter').value,sort:$('sortFilter').value},true)});
get('/api/research/status').then(s=>{if(!s.configured){$('assistantStatus').hidden=false;$('assistantStatus').textContent='分析服务尚未配置，可查询实验数据'}}).catch(()=>{$('assistantStatus').hidden=false;$('assistantStatus').textContent='分析服务状态暂不可用，发送问题时将重试'});
async function initializeResearch(){await load();await routeFromURL();routeReady=true;renderChat();setInterval(()=>{if(!document.hidden)load()},5000)}
initializeResearch();
