/* =========================================================
   离线演示数据与模拟引擎
   后端不可用 / 未授权时启用，保证页面流程完整可体验
   ========================================================= */
(function (global) {
  'use strict';
  const RAG = global.RAG || (global.RAG = {});
  const u = RAG.util;

  const groups = [
    { id: 'demo-g-yn', knowledge_group_name: '云南旅游', knowledge_group_desc: '云南地区景点、路线、住宿与美食知识', is_default: true, faq_num: 128, ku_num: 342 },
    { id: 'demo-g-sc', knowledge_group_name: '四川旅游', knowledge_group_desc: '川西、成都及周边旅行资料', is_default: false, faq_num: 64, ku_num: 180 },
    { id: 'demo-g-all', knowledge_group_name: '全国旅游攻略', knowledge_group_desc: '全国热门目的地通用攻略', is_default: false, faq_num: 210, ku_num: 501 }
  ];

  const documents = [
    { id: 'demo-d-1', doc_name: '云南旅游攻略.pdf', doc_type: 'pdf', file_ext: 'pdf', file_size: 10485760, knowledge_group_name: '云南旅游', status: 'success', stage: 'done', progress: 100, chunk_count: 342, image_count: 18, page_count: 56, created_at: new Date(Date.now() - 3600e3 * 5).toISOString() },
    { id: 'demo-d-2', doc_name: '大理古城导览图.jpg', doc_type: 'image', file_ext: 'jpg', file_size: 2764800, knowledge_group_name: '云南旅游', status: 'success', stage: 'done', progress: 100, chunk_count: 6, image_count: 6, page_count: 1, created_at: new Date(Date.now() - 3600e3 * 26).toISOString() },
    { id: 'demo-d-3', doc_name: '丽江交通与住宿.md', doc_type: 'md', file_ext: 'md', file_size: 48213, knowledge_group_name: '云南旅游', status: 'success', stage: 'done', progress: 100, chunk_count: 24, image_count: 2, page_count: 4, created_at: new Date(Date.now() - 3600e3 * 50).toISOString() },
    { id: 'demo-d-4', doc_name: '川西环线自驾手册.pdf', doc_type: 'pdf', file_ext: 'pdf', file_size: 18874368, knowledge_group_name: '四川旅游', status: 'failed', stage: 'parsing', progress: 34, chunk_count: 0, image_count: 0, page_count: 88, error_message: 'MinerU 解析超时，可重试', created_at: new Date(Date.now() - 3600e3 * 73).toISOString() }
  ];

  /* ---------- 默认测试集（20 题） ---------- */
  const QS = [
    ['云南大理古城有哪些必去景点？', '大理古城内可重点安排五华楼、复兴路、洋人街、人民路；周边可结合崇圣寺三塔、洱海生态廊道与喜洲古镇。'],
    ['大理古城需要门票吗？', '大理古城本身免费开放，古城维护费按当地政策执行；崇圣寺三塔、洱海游船等单独收费。'],
    ['从昆明到大理有哪些交通方式？', '可选择动车或高铁（约 2 小时）、长途汽车或自驾，动车班次密集，最为便捷。'],
    ['丽江古城和束河古镇有什么区别？', '丽江古城规模大、商业与夜生活丰富；束河古镇更安静，适合慢节奏住宿与闲逛。'],
    ['玉龙雪山门票和索道怎么买？', '需购买进山门票，并按线路购买大索道、小索道或牦牛坪索道票，旺季建议提前在官方渠道预约。'],
    ['香格里拉几月份去最合适？', '5 月至 10 月气候较舒适，9 至 10 月秋色最佳；冬季较冷但游客少。'],
    ['泸沽湖怎么去？', '通常从丽江出发，可选择包车、拼车或班车，车程约 3 至 4 小时。'],
    ['西双版纳必去景点有哪些？', '中科院热带植物园、野象谷、曼听公园、告庄西双景是常见选择，可结合夜市体验。'],
    ['腾冲火山热海怎么玩？', '可先游火山地质公园，再前往热海景区看大滚锅，泡温泉建议预留半天。'],
    ['云南旅游最佳季节是什么时候？', '云南全年可游，春秋两季气候最舒适；6 至 8 月为雨季，出行需备雨具。'],
    ['去玉龙雪山会有高原反应吗？', '大索道终点海拔约 4506 米，建议缓慢活动、避免剧烈运动，必要时准备氧气瓶。'],
    ['大理洱海环湖怎么玩？', '可沿环海西路与东路骑行或包车，途经喜洲、双廊、小普陀等点位，环湖约需一整天。'],
    ['丽江到香格里拉怎么走？', '可乘大巴或包车，走丽香高速约 3.5 小时；沿途可停留虎跳峡。'],
    ['云南有哪些特色美食？', '过桥米线、鲜花饼、汽锅鸡、乳扇、野生菌火锅等都是代表性美食。'],
    ['去云南需要准备什么衣物？', '云南昼夜温差大，建议带薄外套与防晒用品；高海拔地区备保暖层。'],
    ['昆明市区有哪些值得去的地方？', '滇池、翠湖公园、云南大学老校区适合市区游览，石林可安排近郊一日游。'],
    ['沙溪古镇值得去吗？', '沙溪保留茶马古道风貌，游客相对少，适合喜欢安静古镇与慢生活的旅行者。'],
    ['云南旅游如何避免高原反应？', '抵达高海拔地区后逐步适应，避免剧烈运动与饮酒，保证休息，必要时吸氧。'],
    ['西双版纳几月去最好？', '11 月至次年 4 月为干季，气候舒适；4 月泼水节热闹但人流较大。'],
    ['云南自由行 7 天路线怎么安排？', '常见路线为昆明—大理—丽江—香格里拉，7 天可各留 1 至 2 天，交通以动车加包车为主。']
  ];

  const defaultCases = QS.map(function (x, i) {
    return { case_index: i + 1, question: x[0], reference_answer: x[1] };
  });

  const datasets = [
    { id: 'demo-ds-default', name: '默认测试集 · 云南 20 题', description: '内置云南旅游问答，覆盖景点、交通、季节与美食', source: 'generated', status: 'ready', progress: 100, case_count: defaultCases.length, knowledge_group_id: null, knowledge_group_name: null, created_at: new Date(Date.now() - 86400e3).toISOString(), cases: defaultCases },
    { id: 'demo-ds-lijiang', name: '丽江专题 · 8 题', description: '丽江、玉龙雪山与泸沽湖相关题目', source: 'upload', status: 'ready', progress: 100, case_count: 8, knowledge_group_id: 'demo-g-yn', knowledge_group_name: '云南旅游', created_at: new Date(Date.now() - 3600e3 * 30).toISOString(), cases: defaultCases.filter(function (c) { return /丽江|玉龙|泸沽湖|束河/.test(c.question); }).slice(0, 8) }
  ];

  const historySession = {
    title: '云南漫游 · 上次会话',
    session_id: 'demo-session-last',
    messages: [
      {
        role: 'assistant',
        content: '从昆明到大理最方便的是乘动车，最快约 2 小时到达，班次密集；如果自驾，走杭瑞高速约 4 小时。抵达大理后建议先入住古城或才村一带，方便次日环洱海。',
        latency_ms: 2380,
        created_at: new Date(Date.now() - 3600e3 * 3).toISOString(),
        citations: [
          { rank: 1, doc_name: '云南旅游攻略.pdf', page_no: 12, type: 'text', score: 0.8921, snippet: '昆明至大理可乘动车，最快约 2 小时到达，昆明南站与大理站间班次密集……', url: '#', image_url: null }
        ]
      },
      {
        role: 'user',
        content: '大理古城需要门票吗？古城里有什么一定要逛的？',
        created_at: new Date(Date.now() - 3600e3 * 2.9).toISOString(),
        citations: []
      },
      {
        role: 'assistant',
        content: '大理古城本身**免费开放**，不收门票（古城维护费按当地政策执行）。\n\n值得优先安排的有：\n- **五华楼**：古城中心的标志建筑，可俯瞰古城屋顶\n- **复兴路 & 人民路**：主街与文艺小店集中\n- **洋人街**：餐饮与咖啡馆密集\n- 周边可顺路去 **崇圣寺三塔** 与 **洱海生态廊道**，这两处单独收费。',
        latency_ms: 2110,
        created_at: new Date(Date.now() - 3600e3 * 2.8).toISOString(),
        citations: [
          { rank: 1, doc_name: '云南旅游攻略.pdf', page_no: 18, type: 'text', score: 0.8731, snippet: '五华楼位于大理古城中心，是古城的标志性建筑之一，登楼可俯瞰古城全景……', url: '#', image_url: null },
          { rank: 2, doc_name: '大理古城导览图.jpg', page_no: 1, type: 'image', score: 0.8104, snippet: '大理古城主要街区与景点分布示意，标注五华楼、复兴路、洋人街位置。', url: '#', image_url: '#' }
        ]
      }
    ]
  };

  /* ---------- 工具 ---------- */
  function hashString(s) {
    let h = 2166136261;
    for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); }
    return h >>> 0;
  }
  function seeded(seed) {
    let a = hashString(seed);
    return function () {
      a |= 0; a = (a + 0x6D2B79F5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
  function round4(v) { return v == null ? null : Math.round(v * 10000) / 10000; }
  function later(list, fn, ms) { const id = setTimeout(fn, ms); list.push(id); return id; }
  function clearAll(list) { list.forEach(clearTimeout); list.length = 0; }

  const DOC_POOL = [
    { doc_name: '云南旅游攻略.pdf', doc_id: 'demo-d-1', pages: [12, 18, 22, 31, 45] },
    { doc_name: '大理古城导览图.jpg', doc_id: 'demo-d-2', pages: [1] },
    { doc_name: '丽江交通与住宿.md', doc_id: 'demo-d-3', pages: [2, 4] }
  ];
  const ROUTE_TIMES = [
    { route: '向量召回', ms: 214 },
    { route: 'HyDE 检索', ms: 1326 },
    { route: 'MCP 联网', ms: 942 },
    { route: 'RRF 融合', ms: 58 },
    { route: 'BGE 重排', ms: 281 }
  ];

  function pickAnswer(q) {
    if (/大理|洱海|崇圣/.test(q)) {
      return {
        answer: '大理古城的核心玩法可以这样安排：\n\n1. **五华楼**：登楼俯瞰古城与苍山，是标志性打卡点；\n2. **复兴路 + 人民路**：主街与文艺小店集中，适合边逛边吃；\n3. **洋人街**：咖啡馆与餐饮密集，晚上更热闹；\n4. 周边顺路去 **崇圣寺三塔** 和 **洱海生态廊道**，建议单独留半天。\n\n古城本身免费开放，三塔、游船等项目需单独购票。旺季建议早上先逛主街，下午去洱海边看日落。',
        citations: daliCitations()
      };
    }
    if (/丽江|玉龙|束河|泸沽湖/.test(q)) {
      return {
        answer: '丽江一线的建议路线：\n\n- **丽江古城**：适合晚上逛，酒吧与餐饮集中；\n- **束河古镇**：更安静，适合住一晚慢慢逛；\n- **玉龙雪山**：记得提前预约进山票与索道，大索道海拔约 4506 米，注意保暖与高反；\n- 若时间充裕，可从丽江包车去 **泸沽湖**，车程约 3 至 4 小时。\n\n住宿建议古城外围，进出方便且更安静。',
        citations: lijiangCitations()
      };
    }
    if (/香格里拉|虎跳峡|梅里/.test(q)) {
      return {
        answer: '香格里拉方向可从丽江出发，走丽香高速约 3.5 小时，途中可停留 **虎跳峡**。\n\n推荐安排：\n- **独克宗古城**：适应海拔、逛龟山公园转经筒；\n- **普达措国家公园**：预留半天到一天；\n- **松赞林寺**：清晨光线最好。\n\n海拔约 3300 米，抵达当天避免剧烈运动，注意保暖。',
        citations: shangriCitations()
      };
    }
    if (/西双版纳|版纳|野象谷|植物园/.test(q)) {
      return {
        answer: '西双版纳建议安排 3 至 4 天：\n\n1. **中科院热带植物园**：东区西区都值得逛，预留大半天；\n2. **野象谷**：看雨林与亚洲象，建议早上前往；\n3. **曼听公园 + 总佛寺**：市区内，半天即可；\n4. **告庄西双景**：晚上逛星光夜市。\n\n11 月至次年 4 月为干季，体感更舒适。',
        citations: xishuangCitations()
      };
    }
    return {
      answer: '根据知识库检索结果，可以按以下思路安排：\n\n- 优先确认目的地的**交通衔接与住宿区域**，把长途移动安排在白天；\n- 核心景点各留半天到一天，避免一天跨太多区域；\n- 云南昼夜温差大，带薄外套与防晒；高海拔地区注意逐步适应；\n- 旺季提前预约门票与索道，节假日错峰出行。\n\n如果你告诉我具体目的地与天数，我可以给出更细的逐日路线。',
      citations: daliCitations()
    };
  }

  function cite(docIdx, pageIdx, rank, score, snippet, type) {
    const d = DOC_POOL[docIdx];
    return {
      chunk_id: d.doc_id + ':' + (pageIdx + 1),
      doc_id: d.doc_id,
      doc_name: d.doc_name,
      page_no: d.pages[pageIdx % d.pages.length],
      type: type || 'text',
      score: score,
      rank: rank,
      snippet: snippet,
      url: '#',
      image_url: type === 'image' ? '#' : null
    };
  }
  function daliCitations() {
    return [
      cite(0, 1, 1, 0.8731, '五华楼位于大理古城中心，是古城的标志性建筑之一，登楼可俯瞰古城全景……'),
      cite(0, 2, 2, 0.8422, '大理古城免费开放，崇圣寺三塔、洱海游船等项目单独收费，建议提前规划……'),
      cite(1, 0, 3, 0.8104, '大理古城主要街区与景点分布示意，标注五华楼、复兴路、洋人街位置。', 'image')
    ];
  }
  function lijiangCitations() {
    return [
      cite(2, 1, 1, 0.9012, '丽江古城与束河古镇相距约 8 公里，束河游客更少，适合安静住宿……'),
      cite(0, 3, 2, 0.8643, '玉龙雪山大索道终点海拔约 4506 米，旺季需提前预约索道时段……'),
      cite(2, 0, 3, 0.7988, '丽江至泸沽湖可包车或乘坐班车，车程约 3 至 4 小时，沿途山路较多。')
    ];
  }
  function shangriCitations() {
    return [
      cite(0, 4, 1, 0.8890, '丽江至香格里拉走丽香高速约 3.5 小时，途中可停留虎跳峡……'),
      cite(2, 3, 2, 0.8211, '独克宗古城海拔约 3300 米，抵达当天建议减少剧烈活动……')
    ];
  }
  function xishuangCitations() {
    return [
      cite(0, 4, 1, 0.8452, '西双版纳干季为 11 月至次年 4 月，4 月泼水节期间游客较多……'),
      cite(1, 0, 2, 0.7820, '中科院热带植物园分东区与西区，建议预留半天以上游览时间。')
    ];
  }

  /* ================= 上传模拟 ================= */
  const STAGES = [
    { key: 'uploaded', label: '上传', dur: 350, from: 0, to: 0 },
    { key: 'parsing', label: '解析', dur: 1700, from: 0, to: 40 },
    { key: 'chunking', label: '切块', dur: 850, from: 40, to: 55 },
    { key: 'embedding', label: '向量化', dur: 2100, from: 55, to: 85 },
    { key: 'indexing', label: '入库', dur: 1000, from: 85, to: 100 }
  ];

  function simulateUpload(file, handlers) {
    const timers = [];
    const t0 = performance.now();
    const docId = u.uid('demo-doc');
    const taskId = u.uid('demo-task');
    const isImg = /^image\//.test(file.type) || /\.(jpe?g|png|webp)$/i.test(file.name);
    const isMd = /\.(md|markdown)$/i.test(file.name);
    const seed = seeded(file.name + file.size);
    const chunkTotal = isImg ? 4 + Math.floor(seed() * 5) : isMd ? 12 + Math.floor(seed() * 24) : 120 + Math.floor(seed() * 260);
    const pageCount = isImg ? 1 : isMd ? 4 + Math.floor(seed() * 6) : 18 + Math.floor(seed() * 48);
    const imageCount = isImg ? 1 : Math.floor(seed() * 16);
    const netDur = 700 + seed() * 900;
    let stageIdx = -1;
    let stageStart = 0;
    let stopped = false;
    let completed = false;
    let phase = 'upload';

    function snap(extra) {
      return Object.assign({
        doc_id: docId,
        task_id: taskId,
        doc_name: file.name,
        file_size: file.size,
        status: 'processing',
        progress: 0,
        stage: 'uploaded',
        chunk_count: 0,
        image_count: 0,
        page_count: pageCount,
        elapsed_ms: performance.now() - t0,
        network_pct: 0,
        phase: phase
      }, extra || {});
    }

    handlers.onStart(snap({ status: 'uploading', phase: 'upload' }));

    const netStart = performance.now();
    const netTimer = setInterval(function () {
      if (stopped) return;
      const p = Math.min(100, ((performance.now() - netStart) / netDur) * 100);
      handlers.onUpdate(snap({ status: 'uploading', phase: 'upload', network_pct: p, elapsed_ms: performance.now() - t0 }));
      if (p >= 100) {
        clearInterval(netTimer);
        phase = 'server';
        stageIdx = 0;
        stageStart = performance.now();
        stageTimer();
      }
    }, 110);
    timers.push(netTimer);

    function stageTimer() {
      const tick = setInterval(function () {
        if (stopped) return;
        const now = performance.now();
        // 阶段推进
        while (stageIdx < STAGES.length - 1 && now - stageStart >= STAGES[stageIdx].dur) {
          stageStart += STAGES[stageIdx].dur;
          stageIdx++;
        }
        const st = STAGES[stageIdx];
        const ratio = st.dur ? Math.min(1, (now - stageStart) / st.dur) : 1;
        const progress = Math.min(99, st.from + (st.to - st.from) * ratio);
        const chunkNow = st.key === 'chunking' || st.key === 'embedding' || st.key === 'indexing'
          ? Math.round(chunkTotal * clamp((progress - 40) / 55, 0, 1)) : 0;
        const last = stageIdx === STAGES.length - 1 && ratio >= 1;
        if (last) completed = true;
        handlers.onUpdate(snap({
          status: last ? 'success' : 'processing',
          stage: last ? 'done' : st.key,
          progress: last ? 100 : progress,
          chunk_count: last ? chunkTotal : chunkNow,
          image_count: last ? imageCount : Math.round(imageCount * clamp((progress - 40) / 60, 0, 1)),
          elapsed_ms: now - t0,
          phase: 'server'
        }));
        if (last) {
          clearInterval(tick);
          handlers.onDone(snap({ status: 'success', stage: 'done', progress: 100, chunk_count: chunkTotal, image_count: imageCount, elapsed_ms: now - t0, phase: 'server' }));
        }
      }, 140);
      timers.push(tick);
    }

    return {
      abort: function () {
        if (completed) return;
        stopped = true;
        clearAll(timers);
        handlers.onUpdate(snap({ status: 'aborted', phase: phase }));
      }
    };
  }

  /* ================= 对话模拟 ================= */
  function simulateChat(question, handlers) {
    const timers = [];
    const t0 = performance.now();
    const picked = pickAnswer(question);
    const sessionId = historySession.session_id;
    const answer = picked.answer;
    const chars = Array.from(answer);
    let i = 0;
    let stopped = false;

    handlers.onStage('connect', 'active');
    later(timers, function () {
      if (stopped) return;
      handlers.onStage('connect', 'done', null, performance.now() - t0);
      handlers.onStage('retrieval', 'active');
    }, 110);

    later(timers, function () {
      if (stopped) return;
      handlers.onStage('retrieval', 'done', {
        routes: ['vector', 'hyde', 'mcp'],
        degraded_routes: [],
        candidate_count: 38,
        reranked_count: picked.citations.length,
        route_times: ROUTE_TIMES
      }, 1760);
      handlers.onStage('generate', 'active');
      later(timers, tick, 320);
    }, 1870);

    function tick() {
      if (stopped) return;
      if (i >= chars.length) {
        handlers.onStage('generate', 'done', null, performance.now() - t0);
        handlers.onStage('citations', 'active');
        later(timers, function () {
          if (stopped) return;
          handlers.onCitations(picked.citations);
          handlers.onStage('citations', 'done', null, 90);
          handlers.onStage('done', 'active');
          later(timers, function () {
            if (stopped) return;
            handlers.onStage('done', 'done', null, 60);
            handlers.onDone({
              session_id: sessionId,
              latency_ms: Math.round(performance.now() - t0),
              fallback: false,
              fallback_reason: null,
              usage: { prompt_tokens: 1480 + Math.floor(Math.random() * 300), completion_tokens: Math.round(chars.length / 1.6), total_tokens: 1700 + Math.floor(Math.random() * 300) }
            });
          }, 110);
        }, 130);
        return;
      }
      const step = 2 + Math.floor(Math.random() * 4);
      const piece = chars.slice(i, i + step).join('');
      i += step;
      handlers.onDelta(piece);
      later(timers, tick, 20 + Math.random() * 22);
    }

    return {
      abort: function () {
        stopped = true;
        clearAll(timers);
      }
    };
  }

  /* ================= 评估模拟 ================= */
  function generateCaseResult(c, idx, seedStr) {
    const rnd = seeded(seedStr + '|' + c.question);
    const fail = rnd() < 0.05;
    const latency = Math.round(1500 + rnd() * 2300 + (rnd() < 0.15 ? 2600 + rnd() * 1800 : 0));
    const ttft = Math.round(260 + rnd() * 620);
    if (fail) {
      return {
        case_index: c.case_index || idx + 1,
        question: c.question,
        reference_answer: c.reference_answer,
        generated_answer: '',
        generated_answer_preview: '',
        retrieved_contexts: [],
        metrics: { context_recall: null, context_precision: null, faithfulness: null, answer_relevancy: null, answer_correctness: null },
        latency_ms: latency,
        ttft_ms: null,
        status: 'failed',
        error_message: rnd() < 0.5 ? '检索整体超时（50421）' : 'LLM 生成失败（50321）'
      };
    }
    const base = {
      context_recall: 0.80 + rnd() * 0.17,
      context_precision: 0.74 + rnd() * 0.20,
      faithfulness: 0.86 + rnd() * 0.12,
      answer_relevancy: 0.82 + rnd() * 0.15,
      answer_correctness: 0.78 + rnd() * 0.17
    };
    if (rnd() < 0.14) {
      const keys = Object.keys(base);
      const k = keys[Math.floor(rnd() * keys.length)];
      base[k] = clamp(base[k] - 0.22 - rnd() * 0.16, 0.3, 0.75);
    }
    const metrics = {};
    Object.keys(base).forEach(function (k) { metrics[k] = round4(clamp(base[k], 0, 0.995)); });
    const answer = '根据知识库检索结果：' + c.reference_answer + ' 建议结合实时天气与开放时间安排行程，旺季提前预约。';
    const contexts = [
      { chunk_id: 'demo-d-1:18', doc_id: 'demo-d-1', doc_name: '云南旅游攻略.pdf', page_no: 18, type: 'text', score: 0.91, text: c.reference_answer + '（演示上下文节选）' },
      { chunk_id: 'demo-d-3:4', doc_id: 'demo-d-3', doc_name: '丽江交通与住宿.md', page_no: 4, type: 'text', score: 0.84, text: '交通与住宿信息示例：动车、包车、班车时刻与住宿区域建议。' }
    ];
    return {
      case_index: c.case_index || idx + 1,
      question: c.question,
      reference_answer: c.reference_answer,
      generated_answer: answer,
      generated_answer_preview: answer.slice(0, 120),
      retrieved_contexts: contexts,
      metrics: metrics,
      latency_ms: latency,
      ttft_ms: ttft,
      status: 'success',
      error_message: null
    };
  }

  function startEval(dataset, handlers) {
    const cases = (dataset.cases && dataset.cases.length ? dataset.cases : defaultCases).slice();
    const runId = u.uid('demo-run');
    const name = '评估 · ' + dataset.name;
    const seed = String(Date.now());
    const t0 = performance.now();
    const results = [];
    const timers = [];
    let i = 0;
    let canceled = false;

    handlers.onStart({ run_id: runId, name: name, total: cases.length });
    later(timers, step, 700);

    function step() {
      if (canceled) return;
      if (i >= cases.length) {
        handlers.onDone({ run_id: runId, results: results, durationMs: performance.now() - t0, canceled: false });
        return;
      }
      const c = cases[i];
      const r = generateCaseResult(c, i, seed);
      results.push(r);
      i++;
      handlers.onCase(r, i, cases.length);
      later(timers, step, 200 + Math.random() * 260);
    }

    return {
      cancel: function () {
        if (canceled) return;
        canceled = true;
        clearAll(timers);
        handlers.onDone({ run_id: runId, results: results, durationMs: performance.now() - t0, canceled: true });
      }
    };
  }

  /* ================= 压测模拟 ================= */
  function pressureTest(count, handlers) {
    const timers = [];
    const requests = [];
    let done = 0;
    let aborted = false;
    const n = count || 5;
    const seed = seeded('pressure|' + Date.now());

    handlers.onStart({ total: n });
    for (let i = 0; i < n; i++) {
      (function (idx) {
        const ttft = Math.round(300 + seed() * 650);
        const total = Math.round(ttft + 1300 + seed() * 2200);
        const ok = seed() > 0.08;
        later(timers, function () {
          if (aborted) return;
          done++;
          const req = { index: idx + 1, ttft_ms: ok ? ttft : null, total_ms: ok ? total : null, ok: ok, status: ok ? 'completed' : 'error' };
          requests.push(req);
          handlers.onProgress({ done: done, total: n, request: req, requests: requests });
          if (done === n) handlers.onDone({ requests: requests });
        }, 900 + idx * 420 + seed() * 1200);
      })(i);
    }

    return {
      abort: function () {
        aborted = true;
        clearAll(timers);
      }
    };
  }

  RAG.demo = {
    groups: groups,
    documents: documents,
    defaultCases: defaultCases,
    datasets: datasets,
    historySession: historySession,
    routeTimes: ROUTE_TIMES,
    pickAnswer: pickAnswer,
    simulateUpload: simulateUpload,
    simulateChat: simulateChat,
    startEval: startEval,
    pressureTest: pressureTest,
    addDataset: function (name, cases, source) {
      const ds = {
        id: u.uid('demo-ds'),
        name: name,
        description: '上传的测试集（离线演示）',
        source: source || 'upload',
        status: 'ready',
        progress: 100,
        case_count: cases.length,
        knowledge_group_id: null,
        knowledge_group_name: null,
        created_at: new Date().toISOString(),
        cases: cases
      };
      datasets.unshift(ds);
      return ds;
    }
  };
})(window);
