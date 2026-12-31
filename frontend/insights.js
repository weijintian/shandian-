// Aggregate view only. All notes and stage changes still go through the CRM.
window.loadInsights = (() => {
  const platformNames = new Map([["douyin", "抖音"], ["xiaohongshu", "小红书"], ["kuaishou", "快手"]]);
  const stageNames = new Map([
    ["pending", "待处理"], ["contacted", "已私信"], ["replied", "已回复"],
    ["booked", "已预约"], ["won", "已成交"], ["wechat_added", "已留资"],
    ["visited", "已到店核销"], ["invalid", "无效"],
  ]);
  const number = value => Number(value).toLocaleString("zh-CN");
  const percent = row => row.customers ? `${Number((100 * row.won / row.customers).toFixed(1))}%` : "—";
  let request = 0;

  function showCustomers(source, status = "all", intent = "all") {
    clearLeadFilters();
    if (source) {
      const select = document.getElementById("filter-platform");
      // Legacy imports may use a platform outside the standard dropdown.
      if (![...select.options].some(option => option.value === source.platform)) {
        select.add(new Option(source.platform, source.platform));
      }
      select.value = source.platform;
      if (source.kind === "keyword") searchFilter = source.task_id;
      if (source.kind === "video") videoFilter = source.video;
    }
    document.getElementById("filter-intent").value = intent;
    document.getElementById("filter-status").value = status;
    activeLeadId = null;
    switchTab("leads");
    window.scrollTo(0, 0);
  }

  function lane(stage) {
    const label = stageNames.get(stage.status);
    return `<div class="sl-lane">
      <button type="button" class="sl-lane-title" data-stage="${stage.status}">
        <span>${label}</span><strong>${number(stage.count)}</strong>
      </button>
      ${stage.items.map(item => `<button type="button" class="sl-person" data-customer="${Number(item.id)}">
        <span><b>${item.demo ? "模拟 · " : ""}${escapeHtml(item.author_name)}</b><small>${escapeHtml(item.intent)} 级</small></span>
        <span>${escapeHtml(item.text)}</span>
      </button>`).join("")}
      ${stage.count > stage.items.length ? `<button type="button" class="sl-link" data-stage="${stage.status}">查看全部 ${number(stage.count)} 人 ›</button>` : ""}
    </div>`;
  }

  function metrics(row, index) {
    const isKeyword = row.kind === "keyword";
    const platform = escapeHtml(platformNames.get(row.platform) || row.platform);
    const name = row.kind ? escapeHtml(row.target) : platform;
    const subtitle = row.kind ? [platform, isKeyword ? "关键词" : "视频", escapeHtml(row.city)].filter(Boolean).join(" · ") : "";
    function cell(field, label) {
      const amount = row[field];
      return `<td data-label="${label}">${amount ? `<button type="button" class="sl-link" data-row="${index}" data-metric="${field}"
         aria-label="${name}，${label} ${number(amount)} 人">${number(amount)}</button>` : "0"}</td>`;
    }
    return `<tr>
      <th scope="row"><span title="${name}">${name}</span>${subtitle ? `<small>${subtitle}</small>` : ""}</th>
      ${cell("customers", "客户")}${cell("high", "高意向")}${cell("priority", "待跟进")}
      ${cell("reached", "已触达")}${cell("won", "成交")}
      <td data-label="成交率"><strong>${percent(row)}</strong></td>
    </tr>`;
  }

  function render(root, data) {
    const {summary, stages, tasks, platforms} = data;
    const rows = [...platforms, ...tasks];
    const stageRow = stages.filter(stage => stageNames.has(stage.status));
    const total = summary.customers;
    const emptyAction = `<button type="button" class="btn btn-primary btn-sm" data-radar>${tasks.length ? "查看采集任务" : "去创建任务"}</button>`;
    function table(title, sources, offset) {
      return `<table aria-label="${title}">
        <thead><tr><th scope="col">${title}</th><th scope="col">客户</th><th scope="col">高意向</th>
          <th scope="col">待跟进</th><th scope="col">已触达</th><th scope="col">成交</th><th scope="col">成交率</th></tr></thead>
        <tbody>${sources.map((row, i) => metrics(row, offset + i)).join("")}</tbody>
      </table>`;
    }
    root.innerHTML = `
      <div class="overview">
        <h2>销售跟进看板</h2>
        <button class="btn btn-secondary btn-sm" type="button" data-refresh>刷新数据</button>
      </div>
      <div class="card">
        <div class="sl-summary">
          <span>累计客户 <b>${number(total)}</b></span>
          <span>高意向 <b>${number(summary.high)}</b></span>
          <span>成交率 <b>${percent(summary)}</b></span>
          ${summary.priority ? `<button type="button" class="btn btn-primary btn-sm" data-priority>跟进 ${number(summary.priority)} 位高意向客户 ›</button>` : ""}
        </div>
        <div class="sl-board">${stageRow.slice(0, 5).map(lane).join("")}</div>
        ${total ? `<div class="sl-other">
          ${stageRow.slice(5).map(stage => `<button type="button" class="sl-link" data-stage="${stage.status}">${stageNames.get(stage.status)} ${number(stage.count)}</button>`).join("")}
          <span>待处理按意向分排序，其他阶段按最近更新排序。</span>
        </div>` : `<div class="sl-blank">还没有客户。采集或导入评论后，可在这里查看跟进进度。${emptyAction}</div>`}
      </div>
      <div class="card sl-sources">
        <div class="card-header">
          <div>
            <h3 class="card-title">获客与转化</h3>
            <p class="card-sub">A、B 级客户中尚未处理的计入待跟进。成交率为已成交人数占本行客户数的比例。点击蓝色数字查看客户。</p>
          </div>
        </div>
        ${platforms.length ? table("来源平台", platforms, 0) : '<p class="card-sub">暂无平台获客记录。</p>'}
        ${tasks.length ? table("监控任务", tasks, platforms.length) : '<p class="card-sub">暂无关键词或视频任务。</p>'}
        ${tasks.length ? '<p class="sl-note">客户按平台账号去重，缺少账号的评论单独计算。每项任务统计关联视频中的客户，同一客户可能出现在多项任务中。</p>' : ""}
      </div>`;
    root.onclick = event => {
      const button = event.target.closest("button");
      if (!button) return;
      const d = button.dataset;
      if ("refresh" in d) return loadInsights();
      if ("radar" in d) return switchTab("radar");
      if ("priority" in d) return showCustomers(null, "pending", "high");
      if (d.stage) return showCustomers(null, d.stage);
      if (d.customer) {
        switchTab("leads", Number(d.customer));
        window.scrollTo(0, 0);
        return;
      }
      if ("row" in d) {
        const status = {reached: "reached", won: "won", priority: "pending"}[d.metric];
        showCustomers(rows[Number(d.row)], status, ["priority", "high"].includes(d.metric) ? "high" : "all");
      }
    };
  }

  return async function loadInsights() {
    const root = document.getElementById("tab-insights");
    const sequence = ++request;
    root.onclick = null;
    root.innerHTML = '<p role="status" class="card">正在统计获客与跟进情况…</p>';
    try {
      const data = await api("/api/insights");
      if (token && sequence === request) render(root, data);
    } catch (error) {
      if (sequence !== request) return;
      root.innerHTML = '<div class="card sl-blank" role="alert">暂时无法加载分析数据。<button type="button" class="btn btn-secondary btn-sm">重试</button></div>';
      root.querySelector("button").onclick = loadInsights;
    }
  };
})();
