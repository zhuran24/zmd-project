export const meta = {
  name: 'area-chain-rederive',
  description: '内带缺口修正版成立以后，把面积这条链（面积预算、空矩形上界、增机面积界）照新常数重写成修正版：一席写正文和推导，两席各自独立复核（一席 GPT、一席 Claude）',
  phases: [
    { title: '写修正版', detail: '一席把三条的新正文、据行和推导写成文稿' },
    { title: '复核', detail: '两席各自独立复核，数字自己重算' },
  ],
}
// __wf_selfheal_v1: agent() null 自动补发一次(hook 注入)
{ const __wf_orig_agent = agent; agent = async (p, o) => { let r = await __wf_orig_agent(p, o); if (r === null) { const __lb = ((o && o.label) || String(p).slice(0, 40)); try { log('[selfheal] null 补发: ' + __lb); } catch (_e) {} r = await __wf_orig_agent(String(p) + '\n\n[selfheal 补发注记:此前同任务席位已死亡;若其留有部分产物请先检查并接续,不重复已完成部分。]', Object.assign({}, o, { label: __lb + ':retry' })); if (r === null) { try { log('[selfheal] ' + __lb + ' 补发仍死,放弃该路'); } catch (_e) {} } } return r; }; }
// __wf_gptschema_v4: 带 schema 的 gpt/gemini 席位把 schema 写进任务开头的 schema: 行，gpt mod（codex-direct）、gemini mod（agy-direct）读这一行(hook 注入)
{ const __wf_gs_seats = ['gpt', 'gemini']; const __wf_gs_agent = agent; agent = (p, o) => (o && o.schema && __wf_gs_seats.includes(o.agentType)) ? __wf_gs_agent('schema: ' + JSON.stringify(o.schema) + '\n' + String(p), o) : __wf_gs_agent(p, o); }
// __wf_seatguard_v4: 每次 agent() 调用时核对席位：model 含 fable 一律拦；没写 agentType/model 一律拦；agentType 'fork' 算继承主会话，主会话不可派时拦；旧席位名、gpt/gemini 带 model 都拦(hook 注入；静态层在 check_seat_dispatch.py)
{ const __wf_sg_agent = agent; const __wf_sg_inherit_ok = false; const __wf_sg_legacy = {"sol": "sol 是旧席位名，新派请写 agentType:'gpt'，默认就是 sol，不用写参数行", "astra": "astra 是旧席位名，新派请写 agentType:'gpt'，任务开头写参数行 model: astra（一行一个，和正文之间空一行）", "pro": "pro 是旧席位名（现在写成 gpt 加参数行 model: pro），只能用 Agent 派；Workflow 里的 gpt 只能用 sol（默认）或 astra", "agy-carbon": "agy-carbon 是旧席位名，新派请写 agentType:'gemini'，默认就是 antigravity 平台的 carbon，不用写参数行", "agy-neon": "agy-neon 是旧席位名，新派请写 agentType:'gemini'，任务开头写参数行 model: neon（一行一个，和正文之间空一行）", "studio-carbon": "studio-carbon 是旧席位名（现在写成 gemini 加参数行 platform: aistudio），只能用 Agent 派；Workflow 里的 gemini 只能用 antigravity 平台的 carbon（默认）或 neon", "studio-argon": "studio-argon 是旧席位名（现在写成 gemini 加参数行 platform: aistudio、model: argon），只能用 Agent 派；Workflow 里的 gemini 只能用 antigravity 平台的 carbon（默认）或 neon", "studio-neon": "studio-neon 是旧席位名（现在写成 gemini 加参数行 platform: aistudio、model: neon），只能用 Agent 派；Workflow 里的 gemini 只能用 antigravity 平台的 carbon（默认）或 neon", "agy-flash": "agy-flash 是旧席位名，新派请写 agentType:'gemini'，默认就是 antigravity 平台的 carbon，不用写参数行", "agy-argon": "agy-argon 是旧席位名，新派请写 agentType:'gemini'，任务开头写参数行 model: neon（一行一个，和正文之间空一行）", "carbon": "carbon 是旧席位名（现在写成 gemini 加参数行 platform: aistudio），只能用 Agent 派；Workflow 里的 gemini 只能用 antigravity 平台的 carbon（默认）或 neon", "argon": "argon 是旧席位名（现在写成 gemini 加参数行 platform: aistudio、model: argon），只能用 Agent 派；Workflow 里的 gemini 只能用 antigravity 平台的 carbon（默认）或 neon", "argon-ultra": "argon-ultra 是旧席位名（现在写成 gemini 加参数行 platform: aistudio、model: argon），只能用 Agent 派；Workflow 里的 gemini 只能用 antigravity 平台的 carbon（默认）或 neon"}; const __wf_sg_has = (d, k) => Object.prototype.hasOwnProperty.call(d, k); agent = (p, o) => { const __m = (o && o.model != null) ? String(o.model) : ''; const __t = (o && o.agentType != null) ? String(o.agentType) : ''; let __why = ''; if (/fable/i.test(__m)) __why = 'model=' + __m + '：fable 不派席'; else if (__wf_sg_has(__wf_sg_legacy, __t)) __why = __wf_sg_legacy[__t]; else if ((__t === 'gpt' || __t === 'gemini') && __m) __why = __t + ' 席不要写 model 选项（这次是 ' + __m + '）：模型写在任务开头的参数行（如 model: ' + (__t === 'gpt' ? 'astra' : 'neon') + '，和正文之间空一行），外层 model 会让它绕过席位直接按那个模型跑；要 Claude 席就只写 model，不写 agentType'; else if (!__m && !__t) __why = '没写 agentType/model，不写席位一律拦'; else if (!__wf_sg_inherit_ok && __t === 'fork') __why = "agentType:'fork'，会继承主会话模型"; if (__why) { const __lb = (o && o.label) || String(p).slice(0, 40); const __msg = '[seatguard] agent() 席位不合规（' + __lb + '）：' + __why + '。每个 agent() 的选项都要带 agentType（gpt/gemini，模型写在任务开头的参数行）或 model（opus/sonnet）。'; try { log(__msg); } catch (_e) {} throw new Error(__msg); } return __wf_sg_agent(p, o); }; }


const ROOT = '（仓库根）'
const SCR = '（草稿目录）/过筛'
const GPT = (effort) => 'model: astra\neffort: ' + effort + '\ncwd: ' + ROOT + '\n\n'

const COMMON = [
  '背景：仓库根 ' + ROOT + ' 是一道游戏《明日方舟：终末地》集成工业的布局优化题（在 70×70 的基地里摆一座工厂，达到产量并让最大空矩形尽量大）。现行规则正文是仓库根下《明日方舟：终末地》游戏规则.txt，题面是 求解任务.txt；正式条文在 求解约束.txt、求解充分条件.txt（每条两行：「条名：正文」和缩进的「据：所引条名」）；规矩见 推导与采纳说明.md（必要条件是任何合格布局都必须满足的性质；正式文件只收推导有实际成本的结论）。',
  '这批 9 月采纳的条文正在照现行规则重核，材料都在 求解器/规则修订/2026-11-28-旧推导过筛/：各条归类.md、第二轮复核-各条结论.md、骨干九条/（内带缺口.md 是「内带缺口」的修正版文稿，各条结论.md、各席全文.json）、后续/（各席全文.json 里「内带缺口：检验逐面计数」是对修正版逐面计数的独立穷举检验，结论是计数成立；后续/内带缺口独立审计/ 是它的报告和程序；后续/面积后果/ 是另一席照修正版算的面积后果：条件推导.md、程序和各档见证）、三审/内带缺口_三审.py（主会话自己对边带面数的清点）。',
  '现在的情况：「内带缺口」的修正版把四机型无箱时的常数从 921 提到了 1002（通式 4(T+F)+K ≥ S+R+273+h+⌈Ω⌉+X₀+Y₀），两席复核未否证，逐面计数另经独立穷举检验和主会话清点。正式文件里引用「内带缺口」的三条——「面积预算」「空矩形上界」「增机面积界」——照旧常数写的句子仍然成立但已经不紧。后续/面积后果/条件推导.md 给出了照新常数能得到的更紧的结论（总上界 1110 降到 1092 等），那份是条件推导，还没有复核。',
  '已经定下的处理：「分叉分支」「取货分级」「传输相位」「接通先后」「判定先后」不再作为条文，不要引用；「来源定序」「准入满额窗口」「封闭植物分区次数界」「轮询均分」「共用接货格余量」「混料轮询分料」暂缓，也不要引用。「方向预算」「回路转弯」「矿石走廊」「贴边条带切线」四条的第二轮复核还没做成：可以用「方向预算」里的记号定义（T、F、A、P、J、E、Ω 的 f 表、X₀、Y₀），但不要把这四条的不等式当已证的前提；确实要用其中某个结论时，在推导里自己重证，或者写明这一步依赖它、列为前提。',
  '规矩：只读，不改仓库里任何文件，不提交。自己写的程序和文稿放在 ' + SCR + '/面积链/ 下。只写核实过的；拿不准的单独写明。',
].join('\n')

const D_SCHEMA = {
  type: 'object',
  properties: {
    三条的修正版: { type: 'array', items: { type: 'object', properties: {
      条名: { type: 'string' }, 正文: { type: 'string' }, 据行: { type: 'string' }, 和原条文比: { type: 'string' } },
      required: ['条名', '正文', '据行', '和原条文比'] } },
    推导概要: { type: 'string', description: '每一步的式子和依据；完整推导写进文稿' },
    用了哪些还没复核完的条文: { type: 'string' },
    数字复算: { type: 'string', description: '每个数怎样算的、程序路径、输出' },
    没能证到的: { type: 'string', description: '条件推导.md 里有、但这次没能独立证出而没写进正文的结论' },
    文稿路径: { type: 'string' },
  },
  required: ['三条的修正版', '推导概要', '用了哪些还没复核完的条文', '数字复算', '没能证到的', '文稿路径'],
}

const R_SCHEMA = {
  type: 'object',
  properties: {
    items: { type: 'array', items: { type: 'object', properties: {
      name: { type: 'string', description: '条名' },
      verdict: { type: 'string', enum: ['未否证', '否证', '修正'] },
      reason: { type: 'string' },
      counterexample_or_gap: { type: 'string', description: '反例或缺的一步；没有写无' },
      revised_text: { type: 'string', description: '结论是修正时写出改过的正文和据行，否则留空' },
    }, required: ['name', 'verdict', 'reason', 'counterexample_or_gap', 'revised_text'] } },
    recompute: { type: 'string', description: '各个数字自己怎样重算的、结果、程序路径；哪些只重跑了别人的程序' },
    unsure: { type: 'string' },
  },
  required: ['items', 'recompute', 'unsure'],
}

phase('写修正版')
const d = await agent(GPT('xhigh') + COMMON + '\n\n' + [
  '你的任务：给「面积预算」「空矩形上界」「增机面积界」三条写修正版。',
  '做法：从占地恒等式和「内带缺口」修正版的不等式出发，自己从头推（可以参考 后续/面积后果/条件推导.md 的路子，但每个数都要自己另写程序重算，不要直接沿用它的程序输出；它的程序可以事后拿来对照）。',
  '1. 每条写出修正版正文（体例照旧：条名不变，正文一段，据行一行），正文只写证得出的；条件推导.md 里的结论，你独立证不出的就不写进正文，另外列出。',
  '2. 上界的每一档（九机型恰为下限且无箱、有增机、有箱、不用桥接器、粉碎机 69 加采种机 17 等）写明：标量式给多少、哪些面积没有合法尺寸（两边都不超过规定、短边至少 6）、哪些尺寸被周边预算或别的条件排除、怎样排除的（枚举了什么、程序在哪）。「上界」只是必要条件，不要求给出达到它的合格布局；但若某一档是靠「局部见证存在」才没被排除的，写明见证只核了哪些条件。',
  '3. 供电桩数 P、占边桩数 J 的范围取自「供电下限」「侧旁供电」「剩余供电格组界」等现行条文，逐一写明用的是哪条、它现在的状态（甲，或乙且第二轮未否证）。',
  '4. 把三条的修正版、完整推导和数字复算写成一份文稿存到 ' + SCR + '/面积链/面积链修正版.md。',
].join('\n'), { label: '面积链：写修正版', phase: '写修正版', agentType: 'gpt', schema: D_SCHEMA })

phase('复核')
function reviewPrompt(d) {
  return COMMON + '\n\n' + [
    '你的任务：独立复核另一席给「面积预算」「空矩形上界」「增机面积界」三条写的修正版（文稿 ' + SCR + '/面积链/面积链修正版.md，它的回报见下）。',
    '请照现行规则、题面和可以引用的条文，自己从头核：每条修正版正文是不是每个合格布局都成立；推导每一步引的依据对不对、有没有把还没复核完的条文当成已证的；每个数字自己另写程序重算一遍（重算不了、只重跑了它的程序的，写明是哪些）；尺寸和周边排除的枚举有没有漏掉情形（比如矩形贴边、从第 2 列或第 2 行开始、宽高交换、47 种取货口排布、占边桩的各种位置）。',
    '逐条给出明确结论：未否证、否证（给具体反例）、修正（写出改过的正文和据行）。',
    '',
    '另一席的回报（JSON）：',
    JSON.stringify(d, null, 1),
  ].join('\n')
}
const [r1, r2] = d ? await Promise.all([
  agent(GPT('xhigh') + reviewPrompt(d), { label: '面积链：复核甲', phase: '复核', agentType: 'gpt', schema: R_SCHEMA }),
  agent(reviewPrompt(d), { label: '面积链：复核乙', phase: '复核', model: 'opus', effort: 'high', schema: R_SCHEMA }),
]) : [null, null]
return { 修正版: d, 复核甲: r1, 复核乙: r2 }
