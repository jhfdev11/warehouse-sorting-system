/* Vue3 版前端（无构建，hash 路由） */
const { createApp, ref, reactive, computed, onMounted, watch, nextTick } = Vue;
const CN_USER = { admin: "管理员", operator: "操作员", supervisor: "主管" };
const cnUser = (n) => CN_USER[n] || n || "";
const { createRouter, createWebHashHistory, useRoute } = VueRouter;

async function api(url, opts) {
  const r = await fetch(url, opts);
  if (r.status === 401) { location.href = "/login"; throw new Error("未登录"); }
  if (!r.ok) {
    let msg = "HTTP " + r.status;
    try { const j = await r.json(); msg = j.detail || msg; } catch (e) {}
    throw new Error(msg);
  }
  return r.json();
}

function today() {
  const d = new Date();
  return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
}

/* ---------------- 复核台 ---------------- */

const OperationStandard = {
  props: ["kind"],
  template: `
  <span style="display:inline-block">
    <button class="btn" style="padding:4px 10px;font-size:12px" @click="show = true">操作标准</button>
    <div v-if="show" class="modal-mask" @click.self="show = false">
      <div class="modal-box" style="max-width:640px">
        <div class="row"><b>{{ title }}</b><button class="btn" style="margin-left:auto" @click="show = false">关闭</button></div>
        <div style="margin-top:12px;font-size:13px;line-height:1.9">
          <div v-for="(x, i) in items" :key="i" style="padding:7px 10px;border-bottom:1px dashed #eef2f8">
            <b style="color:#0369a1">{{ i + 1 }}. {{ x[0] }}</b>
            <div style="color:#475569;margin-top:2px">{{ x[1] }}</div>
          </div>
        </div>
      </div>
    </div>
  </span>`,
  setup(props) {
    const show = ref(false);
    const data = {
      review: ["通过", "运单号、段码、收件人、电话一致，点击通过；系统分配暂存位，状态进入待分拣。",
               "修改后通过", "字段有误但面单可读，人工修改段码/收件人/电话，保存后进入待分拣。",
               "驳回", "面单破损、读不出、不是本仓件；退回重拍区，不进入分拣。",
               "转待定", "段码无法映射大区或超区，转待定区，等主管确认后再分拣。"],
      sort: ["可用件", "自动放行或复核通过的件，状态为已暂存待分拣，才能落格。",
             "落格依据", "段码前 3 位 → 线路编号 → 大区 → 格口；人工可改格口，但必须与线路一致。",
             "异常件", "段码为空、无法映射、地址异常，转 HOLD 或待定区，不占正常格口。",
             "集包规则", "同线路、同一天、同格口装入同一袋；袋满或班次结束封包，封包后打印袋牌。",
             "格口满", "先换袋；仍拥堵开备用格口；连续爆格报主管调整线路。"],
      chute: ["正常", "水位低于 70%，按当前节奏继续分拣。",
              "关注", "70%～90%，提前准备空袋，注意该线路件量。",
              "换袋", "达到 90%，立即封包换袋，不停线。",
              "爆格", "100% 或已满，暂停投该格口，开备用格口/转 HOLD，并报主管。"]
    };
    const title = computed(() => ({ review: "复核判定标准", sort: "分拣集包标准", chute: "格口操作标准" })[props.kind] || "操作标准");
    const items = computed(() => data[props.kind] ? data[props.kind].reduce((a, x, i) => { if (i % 2 === 0) a.push([x, data[props.kind][i + 1]]); return a; }, []) : []);
    return { show, title, items };
  }
};

const ReviewView = {
  components: { OperationStandard },
  template: `
  <div>
    <h1>包裹收货复核台</h1>
    <div class="sub">识别 · 核对 · 暂存 · 转分拣 <OperationStandard kind="review" /></div>
    <div style="display:flex;gap:16px;align-items:flex-start">
      <div class="panel" style="width:330px;flex:0 0 330px;height:calc(100vh - 150px);overflow:auto">
        <div style="display:flex;align-items:center;margin-bottom:10px">
          <b>待复核</b>
          <span class="tag" style="margin-left:8px">{{ pending.length }} 件</span>
          <span class="sub" style="margin-left:auto;margin:0">按入库时间排序</span>
          <button class="btn" style="margin-left:8px;padding:3px 8px;font-size:12px" @click="enableNotify">{{ notifyOn ? '提醒已开' : '开提醒' }}</button>
        </div>
        <div v-if="newCount" style="background:#fff7ed;border:1px solid #fed7aa;color:#b45309;border-radius:8px;padding:6px 8px;font-size:12px;margin-bottom:8px">
          新到 {{ newCount }} 件待复核，请到异常格口取件
        </div>
        <div v-for="(s, i) in pending" :key="s.scan_id" class="list-item" :class="{active: current && current.scan_id === s.scan_id}"
             @click="select(s.scan_id)" style="padding:12px;border-bottom:1px dashed #eef2f8">
          <div style="display:flex;align-items:center;gap:8px">
            <b style="font-size:14px">{{ s.biz_no }}</b>
            <span class="tag" style="margin-left:auto;font-size:11px">{{ (s.created_at||'').slice(5,10) }}</span>
          </div>
          <div style="font-size:12px;color:#8b93a7;margin-top:4px">{{ s.receiver || '未知收件人' }} · {{ (s.created_at||'').slice(11,16) }}</div>
          <div style="font-size:12px;color:#4b5563;margin-top:4px">段码 {{ s.segment || '-' }} · {{ s.carrier || '未判定' }}</div>
          <div style="display:flex;align-items:center;gap:6px;margin-top:6px">
            <span class="tag" style="background:#fff7ed;color:#b45309">异常位 {{ i + 1 }}</span>
            <span style="font-size:12px" :style="{color: waitMin(s) >= 10 ? '#b91c1c' : '#94a3b8'}">已等 {{ waitText(s) }}</span>
          </div>
        </div>
        <div v-if="!pending.length" style="color:#8b93a7;text-align:center;padding:30px">暂无待复核</div>
      </div>

      <div class="panel" style="flex:1;min-width:0">
        <div v-if="!current" style="color:#8b93a7;text-align:center;padding:40px">左侧没有待处理的包裹</div>
        <div v-else>
          <div v-if="current.image_path" style="display:flex;gap:14px;margin-bottom:14px;align-items:flex-start">
            <div style="flex:0 0 300px">
              <img :src="'/api/image?path=' + encodeURIComponent(current.image_path)"
                   @click="preview = '/api/image?path=' + encodeURIComponent(current.image_path)"
                   style="width:300px;height:210px;object-fit:contain;background:#0f172a;border-radius:12px;cursor:zoom-in">
              <div class="sub" style="text-align:center;margin-top:4px">点图看原图</div>
            </div>
            <div class="kv" style="flex:1">
              <div>运单号：<b>{{ current.biz_no }}</b></div>
              <div>段码：<b>{{ current.segment || '-' }}</b>　承运商：{{ current.carrier || '未判定' }}</div>
              <div v-if="current.address">地址：{{ current.address }}</div>
              <div>清晰度：{{ current.sharpness == null ? '-' : Math.round(current.sharpness) }}　段码区：{{ current.seg_sharpness == null ? '-' : Math.round(current.seg_sharpness) }}</div>
              <div>识别时间：{{ (current.created_at || '').replace('T', ' ') }}</div>
              <div v-if="current.pickup_code">取件码：<b>{{ current.pickup_code }}</b></div>
              <div v-if="current.note" style="color:#b45309">依据：{{ current.note }}</div>
              <div style="margin-top:8px">
                <button class="btn" @click="printLabel(current, pending.findIndex(x => x.scan_id === current.scan_id) + 1)">打印异常标签</button>
              </div>
            </div>
          </div>
          <div v-else style="margin-bottom:14px;display:flex;gap:14px;align-items:center;background:#f8fafc;border:1px dashed #cbd5e1;border-radius:12px;padding:14px">
            <div style="flex:0 0 120px;width:120px;height:90px;display:flex;align-items:center;justify-content:center;background:#eef2f8;border-radius:10px;color:#94a3b8;font-size:12px">无照片</div>
            <div class="kv">这条记录没有面单照片（测试数据或历史导入）。<br>可以点「上传新照片」重新拍一张，或直接补录字段。</div>
          </div>

          <div v-if="sug" class="sug">
            <div class="sug-head"><span class="ico" v-html="ICONS.bot"></span>助手建议</div>
            <div v-if="sug.ready">
              <div class="sug-fields">
                <span v-if="sug.fields.biz_no" class="chip"><b>运单号</b>{{ sug.fields.biz_no }}</span>
                <span v-if="sug.fields.segment" class="chip"><b>段码</b>{{ sug.fields.segment }}</span>
                <span v-if="sug.fields.receiver" class="chip"><b>收件人</b>{{ sug.fields.receiver }}</span>
                <span v-if="sug.fields.phone" class="chip"><b>电话</b>{{ sug.fields.phone }}</span>
              </div>
              <div class="sug-line" :style="{color: sugChecks.startsWith('校验全部通过') ? '#047857' : '#b45309'}">
                {{ sugChecks }}
              </div>
              <div class="sug-line" v-if="sugSummary" style="color:#4b5563">{{ sugSummary }}</div>
              <div class="row" style="margin-top:10px;flex-wrap:wrap">
                <button class="btn primary" @click="adopt">采纳建议</button>

                <button class="btn" :disabled="busy" @click="rerecognize">重新识别</button>
              </div>
            </div>
            <div v-else>
              <div class="sug-line" style="color:#6b7280">助手会重新识别一遍并给出字段建议，约 20~40 秒；人工核对更快时可直接自己改。</div>
              <div class="row" style="margin-top:10px;flex-wrap:wrap">
                <button class="btn primary" :disabled="asking" @click="ask">{{ asking ? '识别中…' : '让助手识别' }}</button>
                <button class="btn" :disabled="busy" @click="rerecognize">重新识别</button>
              </div>
            </div>
          </div>

          <div class="field"><label>运单号</label><input v-model="form.biz_no"></div>
          <div class="two">
            <div class="field"><label>收件人</label><input v-model="form.receiver"></div>
            <div class="field"><label>电话</label><input v-model="form.phone"></div>
          </div>
          <div class="two">
            <div class="field"><label>段码</label><input v-model="form.segment"></div>
            <div class="field"><label>暂存位</label>
              <select v-model="form.shelf">
                <option value="">自动分配</option>
                <optgroup v-for="g in shelfGroups" :key="g.zone" :label="g.zone + (g.pending ? '（去向不明才选）' : '')">
                  <option v-for="c in g.codes" :key="c" :value="c">{{ c }}</option>
                </optgroup>
              </select>
            </div>
          </div>
          <div class="field"><label>地址</label><input v-model="form.address"></div>
          <div class="actions">
            <button class="btn primary" :disabled="busy" @click="confirm">确认上架</button>
            <button class="btn" :disabled="busy" @click="save">仅保存</button>
            <button v-if="!form.receiver || !form.phone || current.enrich_status === 'pending' || current.enrich_status === 'failed'"
                    class="btn" :disabled="enriching" @click="enrichCurrent">{{ enriching ? '补充中…' : '补充读取' }}</button>
            <button class="btn danger" :disabled="busy" @click="reject">驳回</button>
            <button class="btn" @click="pickFile"><span class="ico" v-html="ICONS.upload"></span>上传新照片</button>
            <input type="file" accept="image/*" style="display:none" ref="fileInput" @change="upload">
          </div>
          <div class="meta-line">
            承运商 {{ current.carrier || '未判定' }} · 识别时间 {{ (current.created_at||'').replace('T',' ') }}
            · 清晰度 {{ current.sharpness == null ? '-' : Math.round(current.sharpness) }}
            · 段码区 {{ current.seg_sharpness == null ? '-' : Math.round(current.seg_sharpness) }}
          </div>
        </div>
      </div>
    </div>
  </div>
  <div v-if="preview" class="modal-mask" @click.self="preview = ''">
    <div class="modal-box" style="max-width:680px">
      <img :src="preview" style="width:100%;max-height:72vh;object-fit:contain;border-radius:10px">
      <div class="row" style="margin-top:10px;justify-content:flex-end">
        <button class="btn" @click="preview = ''">关闭</button>
      </div>
    </div>
  </div>`,
  setup() {
    const pending = ref([]);
    const current = ref(null);
    const shelves = ref([]);
    const sug = ref(null);
    const busy = ref(false);
    const asking = ref(false);
    const fileInput = ref(null);
    const preview = ref("");
    const form = reactive({ biz_no: "", receiver: "", phone: "", address: "", segment: "", shelf: "" });

    const notifyOn = ref(false);
    const newCount = ref(0);
    const known = new Set();
    let firstLoad = true;
    function beep() {
      try {
        const ctx = new (window.AudioContext || window.webkitAudioContext)();
        const o = ctx.createOscillator(), g = ctx.createGain();
        o.connect(g); g.connect(ctx.destination);
        o.frequency.value = 880; g.gain.value = 0.15;
        o.start(); o.stop(ctx.currentTime + 0.18);
      } catch (e) {}
    }
    function enableNotify() {
      notifyOn.value = true;
      alert("站内提醒已开启：新异常件会在页面内提示并响一声，不再发送浏览器系统通知。");
    }
    function waitText(s) {
      const m = waitMin(s);
      if (m >= 1440) return Math.floor(m / 1440) + " 天";
      if (m >= 60) return Math.floor(m / 60) + " 小时 " + (m % 60) + " 分";
      return m + " 分钟";
    }
    function waitMin(s) {
      const t = (s.created_at || "").replace("T", " ");
      const d = new Date(t.replace(/-/g, "/"));
      if (isNaN(d.getTime())) return 0;
      return Math.max(0, Math.round((Date.now() - d.getTime()) / 60000));
    }
    function printLabel(s, slot) {
      const w = window.open("", "_blank", "width=520,height=420");
      if (!w) return;
      const biz = s.biz_no || "单号未读出";
      w.document.write('<html><head><meta charset="utf-8"><title>异常标签</title>'
        + '<style>@page{size:80mm 50mm;margin:0}html,body{margin:0;padding:0}</style>'
        + '</head><body>'
        + '<div style="width:80mm;height:50mm;box-sizing:border-box;padding:3mm;border:1.5mm solid #000;'
        + 'font-family:Microsoft YaHei,Arial;display:flex;flex-direction:column;justify-content:space-between">'
        + '<div style="font-size:7.5mm;font-weight:800;word-break:break-all;line-height:1.1">' + biz + '</div>'
        + '<div style="font-size:3.8mm">段码 ' + (s.segment || "-") + ' · ' + (s.carrier || "未判定") + '</div>'
        + '<div style="display:flex;justify-content:space-between;align-items:flex-end">'
        + '<div style="font-size:3.4mm;line-height:1.4">入库 ' + (s.created_at || "").replace("T", " ")
        + '<br>异常位 ' + (slot || "-") + '</div>'
        + '<div style="font-size:8mm;font-weight:800">待复核</div></div>'
        + '</div><script>window.onload=function(){window.print()}<\/script></body></html>');
      w.document.close();
    }

    async function loadPending() {
      const rows = await api("/api/scans?status=pending_review&limit=200");
      const fresh = firstLoad ? [] : rows.filter(r => !known.has(r.scan_id));
      rows.forEach(r => known.add(r.scan_id));
      if (!firstLoad && fresh.length && notifyOn.value) {
        beep();
      }
      newCount.value = fresh.length;
      firstLoad = false;
      pending.value = rows;
      if (!pending.value.length) { current.value = null; return; }
      const keep = current.value && rows.some(x => x.scan_id === current.value.scan_id);
      if (!keep) await select(rows[0].scan_id);
    }

    async function select(id) {
      current.value = await api("/api/scans/" + id);
      Object.assign(form, {
        biz_no: current.value.biz_no || "",
        receiver: current.value.receiver || "",
        phone: current.value.phone || "",
        address: current.value.address || "",
        segment: current.value.segment || "",
        shelf: ""
      });
      sug.value = null;
      loadSuggestion(id);
    }

    async function loadSuggestion(id) {
      try { sug.value = await api("/api/scans/" + id + "/suggestion"); } catch (e) { sug.value = null; }
    }

    async function ask() {
      asking.value = true;
      try {
        const r = await api("/api/scans/" + current.value.scan_id + "/suggest", { method: "POST" });
        if (r && r.ok === false) { alert(r.msg || "助手没能给出建议"); }
        await loadSuggestion(current.value.scan_id);
      } catch (e) { alert("助手识别失败：" + e.message); }
      finally { asking.value = false; }
    }

    const sugChecks = computed(() => {
      if (!sug.value) return "";
      if (sug.value.checks) return sug.value.checks;
      return (sug.value.note || "").split("｜")[0] || "";
    });
    const sugSummary = computed(() => {
      if (!sug.value) return "";
      if (sug.value.summary) return sug.value.summary;
      return (sug.value.note || "").split("｜")[1] || "";
    });

    async function rerecognize() {
      busy.value = true;
      try {
        const r = await api("/api/scans/" + current.value.scan_id + "/rerecognize", { method: "POST" });
        const f2 = r.fields || {};
        if (f2.biz_no) form.biz_no = f2.biz_no;
        if (f2.segment) form.segment = f2.segment;
        // 收件人/电话已有值（接口/人工）时不拿 OCR 结果覆盖，避免把完整号换回打码号
        if (f2.receiver && !form.receiver) form.receiver = f2.receiver;
        if (f2.phone && !form.phone) form.phone = f2.phone;
        if (f2.address && !form.address) form.address = f2.address;
        alert("重新识别完成" + (r.checks && r.checks.length ? "，仍存疑：" + r.checks.join("、") : "，校验通过"));
      } catch (e) { alert("重新识别失败：" + e.message); }
      finally { busy.value = false; }
    }

    function adopt() {
      const f = (sug.value && sug.value.fields) || {};
      if (f.biz_no) form.biz_no = f.biz_no;
      // 同上：收件人/电话只填空，接口/人工已有值优先
      if (f.receiver && !form.receiver) form.receiver = f.receiver;
      if (f.phone && !form.phone) form.phone = f.phone;
      if (f.address && !form.address) form.address = f.address;
      if (f.segment) form.segment = f.segment;
    }

    async function doConfirm() {
      busy.value = true;
      try {
        const body = { reviewer: "", shelf: form.shelf || null };
        await api("/api/scans/" + current.value.scan_id + "/confirm", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
        });
        await loadPending();
      } catch (e) { alert("确认失败：" + e.message); }
      finally { busy.value = false; }
    }

    async function save() {
      busy.value = true;
      try {
        await api("/api/scans/" + current.value.scan_id, {
          method: "PUT", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ biz_no: form.biz_no, receiver: form.receiver, phone: form.phone, address: form.address, segment: form.segment })
        });
        await select(current.value.scan_id);
        alert("已保存");
      } catch (e) { alert("保存失败：" + e.message); }
      finally { busy.value = false; }
    }

    async function reject() {
      if (!(await uiConfirm("确定驳回这条单据？", "驳回确认"))) return;
      busy.value = true;
      try {
        await api("/api/scans/" + current.value.scan_id + "/reject?note=" + encodeURIComponent("人工驳回"), { method: "POST" });
        await loadPending();
      } catch (e) { alert("驳回失败：" + e.message); }
      finally { busy.value = false; }
    }

    const enriching = ref(false);
    async function enrichCurrent() {
      if (!current.value || enriching.value) return;
      enriching.value = true;
      try {
        await api("/api/scans/" + current.value.scan_id + "/enrich", { method: "POST" });
        await select(current.value.scan_id);
        await loadPending();
      } catch (e) { alert("补充读取失败：" + e.message); }
      finally { enriching.value = false; }
    }

    function pickFile() { fileInput.value && fileInput.value.click(); }

    async function upload(ev) {
      const file = ev.target.files && ev.target.files[0];
      ev.target.value = "";
      if (!file) return;
      const dataUrl = await new Promise((res, rej) => {
        const fr = new FileReader(); fr.onload = () => res(fr.result); fr.onerror = rej; fr.readAsDataURL(file);
      });
      busy.value = true;
      try {
        const r = await api("/api/recognize/photo", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ image: dataUrl, create: true })
        });
        alert("已识别入库：" + (r.fields.biz_no || "") + (r.saved && r.saved.status === "stored" ? "（自动放行）" : "（待复核）"));
        await loadPending();
      } catch (e) { alert("上传识别失败：" + e.message); }
      finally { busy.value = false; }
    }

    const shelfGroups = computed(() => {
      const groups = {};
      shelves.value.forEach(s => {
        const free = (s.used || 0) < (s.capacity || 1);
        if (!free) return;
        const zone = s.zone || "未分组";
        groups[zone] = groups[zone] || { zone, pending: zone === "待定", codes: [] };
        groups[zone].codes.push(s.code);
      });
      const zones = Object.keys(groups).filter(z => z !== "待定");
      if (groups["待定"]) zones.push("待定");
      return zones.map(z => groups[z]);
    });

    onMounted(async () => {
      try { shelves.value = await api("/api/stats/shelves"); } catch (e) { shelves.value = []; }
      await loadPending();
      setInterval(() => { loadPending().catch(() => {}); }, 5000);
      notifyOn.value = true;
    });

    return { pending, current, sug, busy, asking, form, shelfGroups, fileInput, preview, sugChecks, sugSummary,
             select, ask, adopt, rerecognize, confirm: doConfirm, save, reject, pickFile, upload, ICONS,
             enriching, enrichCurrent, notifyOn, newCount, enableNotify, waitMin, waitText, printLabel };
  }
};

/* ---------------- 异常 ---------------- */
const ExceptionsView = {
  template: `
  <div>
    <h1>异常核验</h1>
    <div class="sub">复核 / 改判 / 驳回明细</div>
    <div class="cards">
      <div class="card"><div class="k">当天异常</div><div class="v">{{ summary['合计'] || 0 }}</div></div>
      <div class="card"><div class="k">复核</div><div class="v">{{ (summary['分类']||{})['复核'] || 0 }}</div></div>
      <div class="card"><div class="k">改判</div><div class="v">{{ (summary['分类']||{})['改判'] || 0 }}</div></div>
      <div class="card"><div class="k">驳回</div><div class="v">{{ (summary['分类']||{})['驳回'] || 0 }}</div></div>
      <div class="card"><div class="k">仍待复核</div><div class="v">{{ summary['待复核剩余'] || 0 }}</div></div>
    </div>
    <div class="panel">
      <div class="row">
        <input type="date" v-model="day" @change="load">
        <span class="sub" style="margin:0">共 {{ rows.length }} 条</span>
      </div>
      <table>
        <thead><tr><th>时间</th><th>类型</th><th>运单号</th><th>承运商</th><th>段码</th><th>原因</th><th>操作人</th></tr></thead>
        <tbody>
          <tr v-for="r in rows" :key="r.id">
            <td>{{ (r.at||'').slice(11,16) }}</td>
            <td><span class="tag">{{ r.kind }}</span></td>
            <td><b>{{ r.biz_no }}</b></td>
            <td>{{ r.carrier || '-' }}</td>
            <td>{{ r.segment || '-' }}</td>
            <td>{{ r.reason || '-' }}</td>
            <td>{{ r.operator || '-' }}</td>
          </tr>
          <tr v-if="!rows.length"><td colspan="7" style="text-align:center;color:#8b93a7">这一天没有异常记录</td></tr>
        </tbody>
      </table>
    </div>
  </div>`,
  setup() {
    const day = ref(today());
    const rows = ref([]);
    const summary = ref({});
    async function load() {
      summary.value = await api("/api/exceptions/summary?date=" + day.value);
      rows.value = await api("/api/exceptions?date=" + day.value);
    }
    onMounted(load);
    return { day, rows, summary, load };
  }
};

const TeamView = {
  template: `
  <div>
    <div class="panel" style="margin-bottom:14px">
      <div class="row" style="flex-wrap:wrap">
        <b>人力调度</b>
        <span class="sub" style="margin:0">当前吞吐 {{ water.pph || 0 }} 件/小时 · 目标 {{ water.staff_suggest || 0 }} 人 · 实际约 {{ water.staff_actual || 0 }} 人</span>
        <span class="tag" v-if="needStaff > 0" style="background:#fff7ed;color:#b45309">缺 {{ needStaff }} 人</span>
        <span class="tag" v-else style="background:#ecfdf5;color:#047857">人力正常</span>
        <button class="btn primary" style="margin-left:auto" :disabled="needStaff <= 0" @click="openScheduler">智能调度</button>
      </div>
      <div v-if="scheduleMsg" class="kv" style="margin-top:8px;color:#0e7490">{{ scheduleMsg }}</div>
      <div v-else class="kv" style="margin-top:8px;color:#94a3b8">缺口按吞吐折算，调度会通知非当前班次的操作员。</div>
    </div>

    <div class="row" style="gap:8px;flex-wrap:wrap;margin-bottom:12px">
      <span class="filter" v-for="d in schedule" :key="d.date"
            :class="{on: d.date === currentDate}" @click="currentDate = d.date">
        {{ d.date.slice(5) }} 周{{ d.weekday }}
      </span>
    </div>

    <div class="board">
      <div class="shift-col" v-for="s in currentDay.shifts" :key="s.shift_no">
        <div class="shift-head">
          <b>{{ s.name }}</b><span>{{ s.time }}</span><span class="cnt">{{ s.members.length }} 人</span>
        </div>
        <div v-for="m in s.members" :key="m.name" class="name-card" @click="openPerson(m, currentDay, s)">
          <div class="card-top">
            <b>{{ cnUser(m.name) }}</b>
            <span class="tag" :style="m.worked ? 'background:#ecfdf5;color:#047857' : 'background:#f1f5f9;color:#94a3b8'">
              {{ m.worked ? '出勤' : '未出勤' }}
            </span>
          </div>
          <div class="card-sub">{{ m.role_cn }}</div>
        </div>
        <div v-if="!s.members.length" class="empty">这个班次没人</div>
      </div>
    </div>

    <div class="panel weather-bar" style="margin-top:16px">
      <div class="weather-left">
        <div class="weather-kicker">当前天气 · {{ weather.城市 || '本地' }} · {{ weather.日期 || '今天' }}</div>
        <div class="weather-main">
          <b>{{ weather.天气 || '--' }}</b>
          <span v-if="weather.最高温 != null">{{ weather.最低温 }}~{{ weather.最高温 }}℃</span>
        </div>
        <div class="weather-meta">
          降水概率 {{ weather.降水概率 == null ? '--' : weather.降水概率 + '%' }} · 风速 {{ weather.风速 == null ? '--' : weather.风速 + ' km/h' }}<span v-if="weather.湿度"> · 湿度 {{ weather.湿度 }}%</span>
        </div>
        <div class="weather-schedule-tag" v-if="weather.天气">排班天气参考</div>
      </div>
      <div class="weather-divider"></div>
      <div class="weather-right">
        <div class="row">
          <b>Agent 提示</b>
          <span class="tag" style="background:#eff6ff;color:#1d4ed8">每 30 分钟刷新</span>
          <span class="sub" style="margin-left:auto;margin:0">{{ weather.更新时间 || '自动查询' }}</span>
          <button class="btn primary" style="margin-left:10px" :disabled="weatherSending || !weather.agent_tip" @click="sendWeatherAdvice">{{ weatherSending ? '发送中…' : '采取建议' }}</button>
        </div>
        <div class="weather-tip">{{ weather.agent_tip || '正在获取本地天气…' }}</div>
        <div v-if="weatherSent" class="sub" style="margin:6px 0 0;color:#047857">{{ weatherSent }}</div>
        <div class="weather-schedule">
          <b>排班建议</b>
          <span>{{ weather.schedule_tip || '根据天气和人力情况给出建议。' }}</span>
        </div>
      </div>
    </div>

    <div v-if="showSched" class="modal-mask" @click.self="showSched = false">
      <div class="modal-box" style="max-width:620px">
        <div class="row"><b>智能调度</b><span class="tag">缺 {{ schedNeed }} 人</span>
          <span class="sub" style="margin-left:auto;margin:0">勾选要通知的人</span></div>
        <div style="max-height:220px;overflow:auto;margin-top:10px;border:1px solid #eef2f8;border-radius:10px">
          <label v-for="c in candidates" :key="c.name" class="srow">
            <input type="checkbox" :value="c.name" v-model="chosen">
            <b>{{ cnUser(c.name) }}</b>
            <span class="tag" style="background:#f1f5f9;color:#64748b">{{ c.shift_no || '未排班' }}</span>
            <span v-if="c.online" class="tag" style="background:#ecfdf5;color:#047857">在线</span>
            <span v-if="c.suggested" class="tag" style="background:#eff6ff;color:#1d4ed8">建议</span>
            <span class="sub" style="margin-left:auto;margin:0">今天 {{ c.worked }} 次</span>
          </label>
          <div v-if="!candidates.length" style="padding:16px;color:#8b93a7;text-align:center">没有可选的人</div>
        </div>
        <div style="margin-top:12px">
          <div class="kv" style="margin-bottom:6px">补充说明（可选，会写进消息）</div>
          <input v-model="draftNote" placeholder="例如：3 号格口爆格，优先到 3 号位" class="sinput">
          <div class="row" style="margin-top:8px">
            <button class="btn" :disabled="drafting" @click="makeDraft">{{ drafting ? '生成中…' : '让 Agent 拟话术' }}</button>
            <span class="sub" style="margin:0">可手动修改下面的消息</span>
          </div>
          <textarea v-model="schedText" rows="5" class="sinput" style="margin-top:8px;resize:vertical"></textarea>
        </div>
        <div class="row" style="margin-top:12px;justify-content:flex-end">
          <button class="btn primary" :disabled="sending || !chosen.length" @click="sendSched">{{ sending ? '发送中…' : '确认通知（' + chosen.length + ' 人）' }}</button>
          <button class="btn" @click="showSched = false">取消</button>
        </div>
      </div>
    </div>

    <div v-if="person" class="modal-mask" @click.self="person = null">
      <div class="modal-box" style="max-width:460px">
        <div class="row">
          <b style="font-size:17px">{{ cnUser(person.name) }}</b>
          <span class="tag">{{ person.role_cn }}</span>
          <span class="sub" style="margin-left:auto;margin:0">{{ person.online ? '在岗' : '不在岗' }}</span>
        </div>
        <div class="detail-grid" style="margin-top:12px">
          <div class="dcell"><span>账号</span><b>{{ person.name }}</b></div>
          <div class="dcell"><span>电话</span><b>{{ person.phone || '未登记' }}</b></div>
          <div class="dcell"><span>班次</span><b>{{ person.shift }}</b></div>
          <div class="dcell"><span>日期</span><b>{{ person.date }}</b></div>
          <div class="dcell"><span>状态</span><b>{{ person.worked ? '今天有出勤' : '今天未出勤' }}</b></div>
          <div class="dcell"><span>角色</span><b>{{ person.role_cn }}</b></div>
        </div>
        <div class="row" style="margin-top:14px;justify-content:flex-end">
          <a class="btn primary" style="text-decoration:none" :href="'#/messages?to=' + encodeURIComponent(person.name)">发消息</a>
          <button class="btn" @click="person = null">关闭</button>
        </div>
      </div>
    </div>
  </div>`,
  setup() {
    const schedule = ref([]);
    const shiftCols = ref([]);
    const currentDate = ref("");
    const person = ref(null);
    const water = ref({});
    const weather = ref({});
    const weatherSending = ref(false);
    const weatherSent = ref("");
    const scheduling = ref(false);
    const scheduleMsg = ref("");
    const showSched = ref(false);
    const candidates = ref([]);
    const chosen = ref([]);
    const schedNeed = ref(0);
    const schedText = ref("");
    const draftNote = ref("");
    const drafting = ref(false);
    const sending = ref(false);

    async function openScheduler() {
      try {
        const r = await api("/api/schedule/candidates");
        candidates.value = r.items || [];
        schedNeed.value = r.need || needStaff.value;
        chosen.value = candidates.value.filter(c => c.suggested).slice(0, schedNeed.value).map(c => c.name);
        const d = await api("/api/schedule/draft", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ need: schedNeed.value, note: "" }) });
        schedText.value = d.text || "";
        showSched.value = true;
      } catch (e) { alert("打开调度失败：" + e.message); }
    }
    async function makeDraft() {
      drafting.value = true;
      try {
        const d = await api("/api/schedule/draft", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ need: schedNeed.value, note: draftNote.value }) });
        schedText.value = d.text || "";
      } catch (e) { alert("生成话术失败：" + e.message); }
      finally { drafting.value = false; }
    }
    async function sendSched() {
      sending.value = true;
      try {
        const r = await api("/api/schedule/notify", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ to: chosen.value, text: schedText.value }) });
        scheduleMsg.value = "已通知 " + (r.sent || []).map(cnUser).join("、") + "，消息已发到「消息」页";
        showSched.value = false;
      } catch (e) { alert("发送失败：" + e.message); }
      finally { sending.value = false; }
    }

    const cnMap = { admin: "管理员", operator: "操作员", supervisor: "主管" };
    const cnUser = (n) => cnMap[n] || n;

    const currentDay = computed(() => {
      return schedule.value.find(d => d.date === currentDate.value) || { shifts: [] };
    });
    const needStaff = computed(() => {
      if (!water.value || water.value.pph_status === "ok" || water.value.pph_status === "high") return 0;
      const s = Number(water.value.staff_suggest || 0);
      const a = Math.max(Number(water.value.staff_actual || 0), Number(water.value.staff_now || 0));
      return Math.max(0, s - a);
    });

    async function loadWeather() {
      try { weather.value = await api("/api/weather?when=today"); } catch (e) {}
    }
    async function sendWeatherAdvice() {
      const w = weather.value || {};
      if (!w.agent_tip) return;
      weatherSending.value = true;
      try {
        const text = "【天气提醒】" + (w.城市 || "本地") + (w.日期 || "今天") + "：" +
          (w.天气 || "") + "，" + (w.最低温 == null ? "" : w.最低温 + "~" + w.最高温 + "℃") +
          "，降水概率 " + (w.降水概率 == null ? "-" : w.降水概率 + "%") +
          "。Agent 提示：" + w.agent_tip + "。排班建议：" + (w.schedule_tip || "按当前排班执行");
        await api("/api/messages", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ to: "all", text }) });
        weatherSent.value = "已发送到全员群";
        setTimeout(() => { weatherSent.value = ""; }, 4000);
      } catch (e) { alert("发送失败：" + e.message); }
      finally { weatherSending.value = false; }
    }
    async function load() {
      try {
        const s = await api("/api/team/schedule?days=7");
        schedule.value = s.days || [];
        shiftCols.value = s.shifts || [];
        if (!currentDate.value && schedule.value.length) currentDate.value = schedule.value[schedule.value.length - 1].date;
      } catch (e) {}
      try { water.value = await api("/api/water-level"); } catch (e) {}
    }
    async function autoSchedule() {
      scheduling.value = true;
      try {
        const r = await api("/api/schedule/auto", { method: "POST" });
        scheduleMsg.value = r.need === 0 ? (r.message || "当前人力够用")
          : ("已通知 " + (r.notified || []).map(cnUser).join("、") + "（需 " + r.need + " 人）");
      } catch (e) { alert("调度失败：" + e.message); }
      finally { scheduling.value = false; }
    }
    function openPerson(m, day, shift) {
      person.value = { ...m, date: day.date + " 周" + day.weekday, shift: shift.name + "（" + shift.time + "）" };
    }
    onMounted(() => { load(); loadWeather(); setInterval(load, 30000); setInterval(loadWeather, 1800000); });
    return { schedule, shiftCols, currentDate, currentDay, person, water, weather, scheduling, scheduleMsg,
             needStaff, autoSchedule, openPerson, cnUser, weatherSending, weatherSent, sendWeatherAdvice,
             showSched, candidates, chosen, schedNeed, schedText, draftNote, drafting, sending,
             openScheduler, makeDraft, sendSched };
  }
};

const DocumentsView = {
  template: `
  <div>
    <h1>库单管理</h1>
    <div class="sub">入库单、出库单、随车单，主管核对确认后才能交接</div>

    <div class="row">
      <select v-model="kind" @change="load" style="padding:9px 14px;border:1px solid var(--line);border-radius:12px">
        <option value="inbound">入库单</option>
        <option value="outbound">出库单</option>
        <option value="trip">随车单</option>
      </select>
      <input type="date" v-model="day" @change="load" style="padding:8px 12px;border:1px solid var(--line);border-radius:12px">
      <button class="btn" @click="load">刷新</button>
      <span class="sub" style="margin-left:auto;margin:0">{{ rows.length }} 张单</span>
    </div>

    <div class="panel" style="margin-bottom:16px">
      <table>
        <thead>
          <tr v-if="kind === 'inbound'"><th>单号</th><th>日期</th><th>件数</th><th>异常</th><th>驳回</th><th>状态</th><th>操作</th></tr>
          <tr v-else><th>单号</th><th>车牌</th><th>班次</th><th>袋数</th><th>件数</th><th>时间</th><th>状态</th><th>操作</th></tr>
        </thead>
        <tbody>
          <tr v-for="r in rows" :key="r.doc_no" @click="open(r)" style="cursor:pointer">
            <template v-if="kind === 'inbound'">
              <td><b>{{ r.doc_no }}</b></td><td>{{ r.date }}</td><td>{{ r.parcels }}</td>
              <td>{{ r.exceptions }}</td><td>{{ r.rejected }}</td>
            </template>
            <template v-else>
              <td><b>{{ r.doc_no }}</b></td><td>{{ r.plate || '-' }}</td><td>{{ r.shift_no || '-' }}</td>
              <td>{{ r.bags }}</td><td>{{ r.parcels }}</td><td>{{ r.at }}</td>
            </template>
            <td><span class="tag" :style="r.status === 'confirmed' ? {background:'#ecfdf5',color:'#047857'} : {background:'#fffbeb',color:'#b45309'}">
              {{ r.status === 'confirmed' ? '已核对' : '待核对' }}</span></td>
            <td>
              <button v-if="canConfirm && r.status !== 'confirmed'" class="btn primary" @click.stop="confirmDoc(r)">核对确认</button>
              <span v-else-if="r.status === 'confirmed'" class="sub" style="margin:0">{{ cnUser(r.confirmed_by) }}</span>
            </td>
          </tr>
          <tr v-if="!rows.length"><td :colspan="kind === 'inbound' ? 7 : 8" style="text-align:center;color:#8b93a7">这一天没有单据</td></tr>
        </tbody>
      </table>
    </div>

    <div v-if="item" class="modal-mask" @click.self="item = null">
      <div class="modal-box" style="max-width:780px">
        <div class="row">
          <b>{{ item.biz_no }}</b>
          <span class="tag">{{ statusText(item.status) }}</span>
          <span class="sub" style="margin-left:auto;margin:0">{{ item.carrier || '未判定' }}</span>
        </div>
        <div style="display:flex;gap:16px;margin-top:12px;align-items:flex-start;flex-wrap:wrap">
          <img v-if="item.image_path" :src="'/api/image?path=' + encodeURIComponent(item.image_path)"
               style="flex:0 0 300px;width:300px;height:230px;object-fit:contain;background:#0f172a;border-radius:10px">
          <div v-else class="galno" style="flex:0 0 300px;width:300px;height:230px">这件没有入库照片</div>
          <div style="flex:1;min-width:240px">
            <div class="detail-grid">
              <div class="dcell"><span>段码</span><b>{{ item.segment || '-' }}</b></div>
              <div class="dcell"><span>承运商</span><b>{{ item.carrier || '未判定' }}</b></div>
              <div class="dcell"><span>重量</span><b>{{ item.weight_kg == null ? '-' : item.weight_kg + ' kg' }}</b></div>
              <div class="dcell"><span>状态</span><b>{{ statusText(item.status) }}</b></div>
            </div>
            <div style="margin-top:10px;background:#f0f9ff;border:1px solid #bae6fd;border-radius:10px;padding:10px">
              <b style="color:#0369a1;font-size:13px">Agent 识别</b>
              <div class="kv" style="margin-top:4px">
                {{ item.scan && item.scan.note ? item.scan.note : '这张单据没有识别依据记录' }}
              </div>
              <div class="kv" v-if="item.scan">识别时间：{{ (item.scan.created_at || '').replace('T',' ') }}</div>
            </div>
          </div>
        </div>
        <div class="row" style="margin-top:12px;justify-content:flex-end">
          <button class="btn" @click="item = null">关闭</button>
        </div>
      </div>
    </div>

    <div class="panel" v-if="detail">
      <div class="row">
        <b>{{ detail.doc_no }}</b>
        <span class="tag">{{ kindLabel(detail.kind) }}</span>
        <span v-if="detail.plate" class="sub" style="margin:0">车牌 {{ detail.plate }} · {{ detail.shift_no }} 班</span>
        <span v-if="detail.bags" class="sub" style="margin:0">{{ detail.bags.length }} 袋 / {{ detail.total_parcels }} 件 / {{ detail.total_weight }} kg</span>
        <div style="margin-left:auto;display:flex;gap:8px">
          <button class="btn" @click="previewDoc">预览打印</button>
          <button class="btn" @click="exportXls">导出 Excel</button>
          <button v-if="detail.kind === 'trip'" class="btn" @click="printDoc">打印随车单</button>
        </div>
      </div>

      <template v-if="detail.kind === 'inbound'">
        <div class="row" style="margin-top:10px;flex-wrap:wrap;gap:8px">
          <div style="flex:1;min-width:280px;background:#f0f9ff;border:1px solid #bae6fd;border-radius:10px;padding:8px 12px;font-size:13px">
            <b style="color:#0369a1">AI 统计</b>
            <span style="color:#334155;margin-left:6px">{{ compare.summary || '还没有上游数据，导入后自动统计' }}</span>
          </div>
          <button class="btn" @click="pickManifest">导入上游信息表</button>
          <input ref="manifestInput" type="file" accept=".xlsx" style="display:none" @change="uploadManifest">
        </div>

        <div v-if="manifest.length" style="overflow:auto;margin-top:10px;max-height:560px">
          <table style="font-size:12px;min-width:1280px">
            <thead><tr>
              <th>序号</th><th>日期</th><th>包牌号</th><th>运单号</th><th>车牌号</th><th>到达时间</th>
              <th>月台</th><th>来源</th><th>件数</th><th>重量</th><th>封签</th><th>完整段码</th>
              <th>入库扫描时间</th><th>是否已出库</th><th>装卸人</th><th>交接人</th><th>备注</th>
            </tr></thead>
            <tbody>
              <tr v-for="(m, i) in manifest" :key="m.bag_no + m.biz_no + i" :style="rowStyle(m)">
                <td>{{ i + 1 }}</td>
                <td>{{ m.arrival_date || '-' }}</td>
                <td><b>{{ m.bag_no }}</b></td>
                <td>{{ m.biz_no }}</td>
                <td>{{ m.plate || '-' }}</td>
                <td>{{ m.arrive_time || '-' }}</td>
                <td>{{ m.dock || '-' }}</td>
                <td>{{ m.source || '-' }}</td>
                <td>{{ m.pieces || 1 }}</td>
                <td>{{ m.weight || '-' }}</td>
                <td>{{ m.seal_status || '-' }}</td>
                <td>{{ m.segment || '-' }}</td>
                <td>{{ scanOf(m.biz_no).created_at ? scanOf(m.biz_no).created_at.replace('T',' ').slice(5,16) : '-' }}</td>
                <td>{{ scanOf(m.biz_no).status ? '已出库' : '否' }}</td>
                <td>{{ m.handyman || '-' }}</td>
                <td>{{ m.handover || '-' }}</td>
                <td style="color:#b91c1c">{{ rowNote(m) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-else style="color:#8b93a7;text-align:center;padding:24px">
          还没有导入上游信息表。导入后这里按包牌号列出运单号和完整段码，并可对照识别结果。
        </div>
      </template>

      <template v-else-if="detail.kind === 'outbound'">
        <div class="row" style="margin-top:10px;flex-wrap:wrap;gap:8px">
          <span class="kv" style="margin:0">本单 <b>{{ detail.bags.length }}</b> 袋 · <b>{{ detail.total_parcels || 0 }}</b> 件</span>
          <span class="kv" style="margin:0">已发运 <b>{{ detail.bags.filter(b => b.status === 'shipped').length }}</b> 袋</span>
          <span class="kv" style="margin:0;color:#b45309">待发运 {{ detail.bags.filter(b => b.status !== 'shipped').length }} 袋</span>
        </div>
        <table style="margin-top:10px;font-size:12px;min-width:1200px">
          <thead><tr>
            <th>序号</th><th>日期</th><th>包牌号</th><th>车牌号</th><th>月台</th><th>装车完成</th>
            <th>发车时间</th><th>出库状态</th><th>件数</th><th>重量</th><th>流向</th>
            <th>封签号</th><th>随车单号</th><th>装卸人</th><th>交接人</th><th>备注</th>
          </tr></thead>
          <tbody>
            <tr v-for="(b, i) in detail.bags" :key="b.bag_no" :style="b.status === 'shipped' ? {} : {background:'#fffbeb'}">
              <td>{{ i + 1 }}</td>
              <td>{{ (b.staged_at || '').slice(0, 10) }}</td>
              <td><b>{{ b.bag_no }}</b></td>
              <td>{{ detail.plate || '-' }}</td>
              <td>{{ b.slot || '-' }}</td>
              <td>{{ (b.staged_at || '').replace('T',' ').slice(11,16) }}</td>
              <td>{{ (b.shipped_at || '').replace('T',' ').slice(11,16) || '-' }}</td>
              <td>{{ b.status === 'shipped' ? '已出库' : '待发运' }}</td>
              <td>{{ b.parcel_count }}</td>
              <td>{{ b.weight || '-' }}</td>
              <td>{{ b.zone }}</td>
              <td>{{ b.seal_no || '-' }}</td>
              <td>{{ b.dispatch_no || '-' }}</td>
              <td>{{ b.handyman || '-' }}</td>
              <td>{{ b.handover || '-' }}</td>
              <td>{{ b.status === 'shipped' ? '' : '还没装车' }}</td>
            </tr>
            <tr v-if="!detail.bags || !detail.bags.length"><td colspan="16" style="text-align:center;color:#8b93a7">这张单没有袋</td></tr>
          </tbody>
        </table>
      </template>

      <template v-else>
        <div class="row" style="margin-top:10px;flex-wrap:wrap;gap:8px">
          <span class="kv" style="margin:0">车牌 <b>{{ detail.plate || '-' }}</b></span>
          <span class="kv" style="margin:0">班次 <b>{{ detail.shift_no || '-' }}</b></span>
          <span class="kv" style="margin:0">{{ detail.bags.length }} 包 / {{ detail.total_parcels || 0 }} 件</span>
        </div>
        <table style="margin-top:10px;font-size:12px;min-width:1100px">
          <thead><tr>
            <th>序号</th><th>到达时间</th><th>离开时间</th><th>交接网点/站点</th><th>包牌号</th>
            <th>运单号（抽检/主单）</th><th>交接件数</th><th>交接人签字</th><th>异常记录</th>
          </tr></thead>
          <tbody>
            <tr v-for="(b, i) in detail.bags" :key="b.bag_no">
              <td>{{ i + 1 }}</td>
              <td>{{ (b.staged_at || '').replace('T',' ').slice(11,16) }}</td>
              <td>{{ (b.shipped_at || '').replace('T',' ').slice(11,16) || '-' }}</td>
              <td>{{ b.zone }}</td>
              <td><b>{{ b.bag_no }}</b></td>
              <td>{{ b.main_biz_no || '-' }}</td>
              <td>{{ b.parcel_count }}</td>
              <td>-</td>
              <td></td>
            </tr>
            <tr v-if="!detail.bags || !detail.bags.length"><td colspan="9" style="text-align:center;color:#8b93a7">这张单没有袋</td></tr>
          </tbody>
        </table>
      </template>
    </div>
  </div>`,
  setup() {
    const kind = ref("inbound");
    const day = ref(new Date().toISOString().slice(0, 10));
    const rows = ref([]);
    const detail = ref(null);
    const item = ref(null);
    const manifest = ref([]);
    const compare = ref({});
    const scansMap = ref({});
    const manifestInput = ref(null);
    const STATUS_CN = { stored: "已入库", pending_review: "待复核", rejected: "已驳回", sorted: "已落格", bagged: "已集包", staged: "已入区", shipped: "已发运" };
    const statusText = (s) => STATUS_CN[s] || s || "-";
    async function openItem(it) {
      let scan = null;
      try { scan = await api("/api/scans/lookup?biz_no=" + encodeURIComponent(it.biz_no)); } catch (e) {}
      item.value = { ...it, scan };
    }
    const me = ref(null);
    const canConfirm = computed(() => me.value && (me.value.role === "supervisor" || me.value.role === "admin"));

    async function load() {
      rows.value = await api("/api/documents?kind=" + kind.value + "&date=" + day.value);
      detail.value = null;
      await loadUpstream();
    }
    async function open(r) {
      detail.value = await api("/api/documents/" + encodeURIComponent(r.doc_no) + "?kind=" + kind.value);
    }
    function scanOf(biz) { return scansMap.value[biz] || {}; }
    function rowStyle(m) {
      const s = scanOf(m.biz_no);
      if (!s.status) return { background: "#fef2f2" };
      if (s.segment && m.segment && s.segment !== m.segment) return { background: "#fff7ed" };
      return {};
    }
    function rowNote(m) {
      const s = scanOf(m.biz_no);
      if (!s.status) return "系统未识别到这一件";
      if (s.segment && m.segment && s.segment !== m.segment)
        return "段码不一致：上游 " + m.segment + " / 系统 " + s.segment + "，需复核";
      return "";
    }
    function pickManifest() { manifestInput.value && manifestInput.value.click(); }
    async function loadUpstream() {
      if (kind.value !== "inbound") return;
      try { manifest.value = await api("/api/upstream?date=" + day.value); } catch (e) { manifest.value = []; }
      try { compare.value = await api("/api/upstream/compare?date=" + day.value); } catch (e) { compare.value = {}; }
      try {
        const rows = await api("/api/scans?limit=500");
        const m = {};
        rows.forEach(r => { m[r.biz_no] = r; });
        scansMap.value = m;
      } catch (e) { scansMap.value = {}; }
    }
    async function uploadManifest(ev) {
      const f = ev.target.files && ev.target.files[0];
      ev.target.value = "";
      if (!f) return;
      const b64 = await new Promise((res, rej) => {
        const fr = new FileReader();
        fr.onload = () => res(String(fr.result).split(",")[1] || "");
        fr.onerror = rej;
        fr.readAsDataURL(f);
      });
      try {
        const r = await api("/api/upstream/upload", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ filename: f.name, content: b64 }) });
        alert("已导入：" + r.bags + " 个包牌号 / " + r.parcels + " 条运单");
        await loadUpstream();
      } catch (e) { alert("导入失败：" + e.message); }
    }
    async function confirmDoc(r) {
      if (!(await uiConfirm("确认这张单核对无误？", "单据核对"))) return;
      await api("/api/documents/" + encodeURIComponent(r.doc_no) + "/confirm", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind: kind.value })
      });
      await load();
    }
    function openImage(path) { window.open("/api/image?path=" + encodeURIComponent(path), "_blank"); }
    function exportCsv() {
      const d = detail.value;
      if (!d) return;
      let rows = [];
      if (d.kind === "inbound") {
        rows = [["运单号", "承运商", "段码", "重量kg", "状态"]].concat(
          (d.items || []).map(i => [i.biz_no, i.carrier, i.segment, i.weight_kg, i.status]));
      } else {
        rows = [["袋号", "大区", "货位", "件数", "重量kg", "入区时间"]].concat(
          (d.bags || []).map(b => [b.bag_no, b.zone, b.slot, b.parcel_count, b.weight, b.staged_at]));
      }
      const csv = "\ufeff" + rows.map(r => r.map(v => '"' + String(v == null ? "" : v).replace(/"/g, '""') + '"').join(",")).join("\n");
      const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = d.doc_no + ".csv";
      a.click();
      URL.revokeObjectURL(a.href);
    }
    function exportXls() {
      const d = detail.value;
      if (!d) return;
      let head = [], body = [];
      if (d.kind === "inbound") {
        head = ["运单号", "承运商", "段码", "重量kg", "状态"];
        body = (d.items || []).map(i => [i.biz_no, i.carrier, i.segment, i.weight_kg, i.status]);
      } else {
        head = ["袋号", "大区", "货位", "件数", "重量kg", "入区时间"];
        body = (d.bags || []).map(b => [b.bag_no, b.zone, b.slot, b.parcel_count, b.weight, b.staged_at]);
      }
      const esc = v => String(v == null ? "" : v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
      const table = "<table border='1'><tr><td colspan='" + head.length + "'><b>" + esc(kindLabel(d.kind)) + " " + esc(d.doc_no) + "</b></td></tr>"
        + "<tr><td colspan='" + head.length + "'>导出时间：" + esc(new Date().toLocaleString()) + "</td></tr>"
        + "<tr>" + head.map(h => "<th>" + esc(h) + "</th>").join("") + "</tr>"
        + body.map(r => "<tr>" + r.map(v => "<td>" + esc(v) + "</td>").join("") + "</tr>").join("")
        + "</table>";
      const html = "<html><head><meta charset='utf-8'><style>table{border-collapse:collapse;font-family:宋体;font-size:12px}th,td{border:1px solid #333;padding:4px 6px;text-align:left}th{background:#eaf4ff}</style></head><body>" + table + "</body></html>";
      const blob = new Blob(["﻿" + html], { type: "application/vnd.ms-excel;charset=utf-8" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = d.doc_no + ".xls";
      a.click();
      URL.revokeObjectURL(a.href);
    }
    function previewDoc() {
      const d = detail.value;
      if (!d) return;
      let head, rows;
      if (kind.value === "inbound") {
        head = ["序号", "日期", "包牌号", "运单号", "车牌号", "到达时间", "月台", "来源", "件数", "重量", "封签", "完整段码", "入库扫描时间", "是否出库", "备注"];
        rows = manifest.value.length
          ? manifest.value.map((m, i) => [i + 1, m.arrival_date, m.bag_no, m.biz_no, m.plate, m.arrive_time,
              m.dock, m.source, m.pieces, m.weight, m.seal_status, m.segment,
              scanOf(m.biz_no).created_at ? scanOf(m.biz_no).created_at.slice(0, 16) : "-",
              scanOf(m.biz_no).status ? "是" : "否", ""])
          : [];
      } else {
        head = ["序号", "日期", "包牌号", "车牌号", "月台", "装车完成", "发车", "状态", "件数", "重量", "流向", "封签号", "随车单号", "装卸", "交接"];
        rows = (d.bags || []).map((b, i) => [i + 1, (b.staged_at || "").slice(0, 10), b.bag_no, d.plate || "-",
          b.slot || "-", (b.staged_at || "").slice(11, 16), (b.shipped_at || "").slice(11, 16) || "-",
          b.status === "shipped" ? "已出库" : "待发运", b.parcel_count, b.weight || "-", b.zone, "-",
          b.dispatch_no || "-", "-", "-"]);
      }
      const esc = (v) => String(v == null ? "" : v).replace(/&/g, "&amp;").replace(/</g, "&lt;");
      const thead = head.map(h => "<th>" + h + "</th>").join("");
      const tbody = rows.map(r => "<tr>" + r.map(c => "<td>" + esc(c) + "</td>").join("") + "</tr>").join("");
      const w = window.open("", "_blank", "width=1100,height=800");
      if (!w) return;
      w.document.write('<html><head><meta charset="utf-8"><title>' + d.doc_no + '</title>'
        + '<style>@page{size:A4 landscape;margin:10mm}body{font-family:Microsoft YaHei,Arial;margin:0;color:#111}'
        + 'h2{font-size:15px;margin:0 0 4px}.meta{font-size:11px;color:#555;margin-bottom:6px}'
        + 'table{border-collapse:collapse;width:100%;font-size:9px}th,td{border:1px solid #444;padding:3px 4px;text-align:left}'
        + 'th{background:#f1f5f9}.bar{margin-bottom:8px}button{padding:6px 14px;margin-right:8px;cursor:pointer}'
        + '</style></head><body>'
        + '<div class="bar"><button onclick="window.print()">打印</button><button onclick="window.close()">关闭</button></div>'
        + '<h2>昆明分拣中心　' + (kindLabel(d.kind) || "") + '</h2>'
        + '<div class="meta">单号：' + d.doc_no + '　日期：' + (d.date || "") + '　车牌：' + (d.plate || "-") + '　共 ' + rows.length + ' 行</div>'
        + '<table><thead><tr>' + thead + '</tr></thead><tbody>' + tbody + '</tbody></table>'
        + '<div style="margin-top:14px;font-size:10px">装卸人：____________　交接人：____________　主管：____________</div>'
        + '</body></html>');
      w.document.close();
    }
    function printDoc() {
      window.open("/doc-print?doc=" + encodeURIComponent(detail.value.doc_no) + "&kind=" + detail.value.kind, "_blank");
    }
    const kindLabel = (k) => ({ inbound: "入库单", outbound: "出库单", trip: "随车单" })[k] || k;

    onMounted(async () => {
      try { me.value = await api("/api/auth/me"); window.__me = me.value; } catch (e) {}
      await load();
    });
    return { kind, day, rows, detail, item, manifest, compare, scansMap, manifestInput, exportXls,
             canConfirm, load, open, confirmDoc, printDoc, kindLabel, exportCsv, openImage, openItem,
             statusText, scanOf, pickManifest, uploadManifest, previewDoc, cnUser, rowStyle, rowNote };
  }
};

/* ---------------- 内部消息 ---------------- */
const MessagesView = {
  template: `
  <div class="msg-wrap">
    <aside class="msg-side">
      <input v-model="search" placeholder="搜索联系人" class="msg-search">
      <div class="contact" v-for="c in shownContacts" :key="c.name"
           :class="{active: selected === c.name}" @click="pick(c.name)">
        <div class="avatar" :style="{background: colorOf(c)}">{{ initialOf(c) }}</div>
        <div class="cmeta">
          <b>{{ c.label }}</b>
          <span class="preview">{{ c.preview || c.role_cn }}</span>
        </div>
        <div class="cright">
          <span class="ctime">{{ c.time }}</span>
          <span v-if="unread[c.name]" class="ubadge">{{ unread[c.name] }}</span>
        </div>
      </div>
      <div v-if="!shownContacts.length" class="sub" style="padding:16px;text-align:center">没有匹配的人</div>
    </aside>

    <section class="msg-main">
      <header class="msg-head">
        <div class="avatar" :style="{background: colorOf(current)}">{{ initialOf(current) }}</div>
        <div>
          <div style="font-weight:700">{{ current.label }}</div>
          <div class="sub" style="margin:0">{{ current.role_cn }} · 每 8 秒自动刷新</div>
        </div>
        <button v-if="selected === 'all'" class="btn" style="margin-left:auto" @click="reportGroup">让助手汇报</button>
      </header>

      <div class="msg-list" ref="box">
        <div v-if="!thread.length" class="msg-empty">
          <div class="empty-title">还没有消息</div>
          <div class="empty-sub">主管调配人手、员工互相通知，都可以从这里发。</div>
          <div class="quick">
            <span class="qchip" v-for="q in quickPhrases" :key="q" @click="text = q">{{ q }}</span>
          </div>
        </div>

        <template v-for="(m, i) in thread" :key="m.id">
          <div v-if="i === 0 || dayOf(thread[i-1].at) !== dayOf(m.at)" class="day-sep">{{ dayLabel(m.at) }}</div>
          <div class="mrow" :class="{own: m.from_name === me}">
            <div class="avatar small" :style="{background: m.from_name === me ? '#2563eb' : '#f1f5f9', color: m.from_name === me ? '#fff' : '#475569'}">
              {{ (m.from_name || '?').slice(0, 1).toUpperCase() }}
            </div>
            <div class="mbubble-wrap">
              <div class="bubble" :class="{own: m.from_name === me}">{{ m.text }}</div>
              <div class="mtime">{{ m.from_name }}<span v-if="m.to_name === 'all'"> · 全员</span> · {{ (m.at || '').slice(11, 16) }}</div>
            </div>
          </div>
        </template>
      </div>

      <footer class="msg-foot">
        <div class="quick" v-if="thread.length">
          <span class="qchip" v-for="q in quickPhrases.slice(0, 3)" :key="q" @click="text = q">{{ q }}</span>
        </div>
        <div class="inputrow">
          <textarea v-model="text" rows="2" :placeholder="selected === 'all' ? '在群里 @助手 提问，比如：@助手 汇报当前进度' : ('发给 ' + selected)"
                    @keydown.enter.exact.prevent="send"></textarea>
          <button class="btn primary" @click="send">发送</button>
        </div>
      </footer>
    </section>
  </div>
  `,
  setup() {
    const me = ref("");
    const users = ref([]);
    const convs = ref({});
    const selected = ref("all");
    const thread = ref([]);
    const text = ref("");
    const unread = ref({});
    const search = ref("");
    const box = ref(null);
    const quickPhrases = ["3 号线缺人，来两个人", "2 号格口快满了，准备换袋", "这批件比较急，先处理", "晚班提前十分钟到岗"];

    const ROLE_COLOR = { operator: "#dbeafe", supervisor: "#fef3c7", admin: "#e2e8f0" };
    const colorOf = (c) => (c && c.name === "all") ? "#e0f2fe" : (ROLE_COLOR[(c && c.role) || ""] || "#f1f5f9");
    const initialOf = (c) => (c && c.name === "all") ? "全" : ((c && c.label || "?").slice(0, 1).toUpperCase());

    const contacts = computed(() => {
      const list = [{ name: "all", label: "全员", role: "", role_cn: "广播" }];
      users.value.forEach(u => { if (u.name !== me.value) list.push({ name: u.name, label: u.name, role: u.role, role_cn: u.role_cn }); });
      return list.map(c => {
        const conv = convs.value[c.name] || {};
        return Object.assign({}, c, { preview: conv.last || "", time: conv.at ? conv.at.slice(11, 16) : "" });
      });
    });
    const shownContacts = computed(() => contacts.value.filter(c =>
      !search.value || c.label.indexOf(search.value) >= 0 || c.role_cn.indexOf(search.value) >= 0));
    const current = computed(() => contacts.value.find(c => c.name === selected.value) ||
      { name: selected.value, label: selected.value, role_cn: "", role: "" });

    const dayOf = (s) => (s || "").slice(0, 10);
    function dayLabel(s) {
      const d = dayOf(s);
      const t = new Date();
      const today = t.getFullYear() + "-" + String(t.getMonth() + 1).padStart(2, "0") + "-" + String(t.getDate()).padStart(2, "0");
      return d === today ? "今天" : d;
    }

    async function loadUnread() {
      try {
        const u = await api("/api/messages/unread");
        const m = Object.assign({}, u.by_sender || {});
        if (u.broadcast) m.all = u.broadcast;
        unread.value = m;
      } catch (e) {}
    }
    async function loadConvs() {
      try {
        const rows = await api("/api/messages/conversations");
        const m = {};
        rows.forEach(r => { m[r.other] = r; });
        convs.value = m;
      } catch (e) {}
    }
    async function loadThread() {
      thread.value = await api("/api/messages?with_name=" + encodeURIComponent(selected.value));
      await api("/api/messages/read", { method: "POST", headers: { "Content-Type": "application/json" },
                                       body: JSON.stringify({ with: selected.value }) });
      await Promise.all([loadUnread(), loadConvs()]);
      const el = box.value; if (el) el.scrollTop = el.scrollHeight;
    }
    function pick(name) { selected.value = name; thread.value = []; loadThread(); }
    async function reportGroup() {
      try {
        await api("/api/agent/group-report", { method: "POST" });
        await loadThread();
      } catch (e) { alert("汇报失败：" + e.message); }
    }
    async function send() {
      const t = text.value.trim();
      if (!t) return;
      if (selected.value === "assistant") {
        text.value = "";
        await api("/api/messages/assistant", { method: "POST", headers: { "Content-Type": "application/json" },
                                              body: JSON.stringify({ to: "assistant", text: t }) });
        await loadThread();
        return;
      }
      await api("/api/messages", { method: "POST", headers: { "Content-Type": "application/json" },
                                   body: JSON.stringify({ to: selected.value, text: t }) });
      text.value = "";
      await loadThread();
    }

    onMounted(async () => {
      try { me.value = (await api("/api/auth/me")).name; } catch (e) {}
      users.value = await api("/api/users/brief");
      const m = location.hash.match(/[?&]to=([^&]+)/);
      if (m) selected.value = decodeURIComponent(m[1]);
      await Promise.all([loadConvs(), loadUnread()]);
      loadThread();
      setInterval(() => { loadThread().catch(() => {}); }, 8000);
    });
    return { me, users, convs, selected, thread, text, unread, search, box, quickPhrases,
             contacts, shownContacts, current, colorOf, initialOf, pick, send, dayOf, dayLabel, reportGroup };
  }
};

/* ---------------- 过磅 ---------------- */
const WeighView = {
  template: `
  <div>
    <h1>过磅</h1>
    <div class="sub">整车进货、单件、集包、装车出库，四道秤防止少件和错装</div>

    <div class="cards">
      <div class="card"><div class="k">今日过磅</div><div class="v">{{ summary.total || 0 }}</div></div>
      <div class="card"><div class="k">需要复检</div><div class="v" :style="{color: summary.recheck ? '#b91c1c' : '#059669'}">{{ summary.recheck || 0 }}</div></div>
      <div class="card"><div class="k">整车进货</div><div class="v">{{ kindCount('truck_in') }}</div></div>
      <div class="card"><div class="k">单件</div><div class="v">{{ kindCount('parcel') }}</div></div>
      <div class="card"><div class="k">集包</div><div class="v">{{ kindCount('bag') }}</div></div>
      <div class="card"><div class="k">装车出库</div><div class="v">{{ kindCount('truck_out') }}</div></div>
    </div>

    <div class="panel" style="margin-bottom:16px">
      <div class="row">
        <span class="filter" v-for="k in kinds" :key="k.value"
              :class="{on: kind === k.value}" @click="switchKind(k.value)">{{ k.label }}</span>
      </div>
      <div class="row" style="margin-top:12px;flex-wrap:wrap">
        <input v-model="refText" :placeholder="hint" style="flex:1;min-width:220px;padding:10px 14px;border:1px solid var(--line);border-radius:12px">
        <input v-model.number="weight" type="number" step="0.01" placeholder="重量 kg" style="width:150px;padding:10px 14px;border:1px solid var(--line);border-radius:12px">
        <input v-if="kind === 'truck_in' || kind === 'truck_out'" v-model.number="expected" type="number" step="0.01"
               placeholder="应重 kg（可空）" style="width:170px;padding:10px 14px;border:1px solid var(--line);border-radius:12px">
        <button class="btn primary" @click="submit">过磅</button>
      </div>
      <div class="sub" style="margin-top:8px">容差：整车 5% · 单件 20% · 集包 3% · 装车出库 2%，超过就判复检</div>

      <div v-if="result" style="margin-top:12px;padding:12px 14px;border-radius:12px;font-size:13px"
           :style="{background: result.status === 'recheck' ? '#fef2f2' : '#ecfdf5',
                    border: '1px solid ' + (result.status === 'recheck' ? '#fecaca' : '#a7f3d0'),
                    color: result.status === 'recheck' ? '#b91c1c' : '#047857'}">
        {{ result.kind_cn }} {{ result.ref }}：{{ result.weight }} kg
        <template v-if="result.expected">，应重 {{ result.expected }} kg，误差 {{ result.diff_pct }}%（容差 {{ result.tolerance_pct }}%）</template>
        —— {{ result.msg }}
      </div>
    </div>

    <div class="panel">
      <div class="row"><b>今日过磅记录</b><span class="sub" style="margin:0">超容差的会标红</span></div>
      <table style="margin-top:10px">
        <thead><tr><th>时间</th><th>类型</th><th>单号</th><th>重量</th><th>应重</th><th>误差</th><th>状态</th><th>操作人</th></tr></thead>
        <tbody>
          <tr v-for="r in rows" :key="r.id">
            <td>{{ (r.at||'').slice(11,16) }}</td>
            <td>{{ kindLabel(r.kind) }}</td>
            <td><b>{{ r.ref }}</b></td>
            <td>{{ r.weight_kg }} kg</td>
            <td>{{ r.expected_kg == null ? '-' : r.expected_kg + ' kg' }}</td>
            <td :style="{color: r.status === 'recheck' ? '#b91c1c' : '#4b5563'}">{{ r.diff_pct == null ? '-' : r.diff_pct + '%' }}</td>
            <td><span class="tag" :style="r.status === 'recheck' ? {background:'#fef2f2',color:'#b91c1c'} : {background:'#ecfdf5',color:'#047857'}">{{ r.status === 'recheck' ? '复检' : '正常' }}</span></td>
            <td>{{ r.operator || '-' }}</td>
          </tr>
          <tr v-if="!rows.length"><td colspan="8" style="text-align:center;color:#8b93a7">今天还没有过磅记录</td></tr>
        </tbody>
      </table>
    </div>
  </div>`,
  setup() {
    const kinds = [
      { value: "truck_in", label: "整车进货" },
      { value: "parcel", label: "单件" },
      { value: "bag", label: "集包" },
      { value: "truck_out", label: "装车出库" }
    ];
    const kind = ref("parcel");
    const refText = ref("");
    const weight = ref(null);
    const expected = ref(null);
    const result = ref(null);
    const rows = ref([]);
    const summary = ref({});

    const hint = computed(() => ({
      truck_in: "车牌号，如 川A12345",
      parcel: "运单号，如 76407322673216",
      bag: "袋号，如 261128-XN-1",
      truck_out: "发运单号，如 S3-20261130"
    })[kind.value]);
    const kindLabel = (k) => (kinds.find(x => x.value === k) || {}).label || k;
    const kindCount = (k) => (summary.value.by_kind || {})[k] || 0;

    async function load() {
      const today = todayStr();
      rows.value = await api("/api/weighings?date=" + today + "&limit=50");
      summary.value = await api("/api/weigh/summary?date=" + today);
    }
    function switchKind(k) { kind.value = k; refText.value = ""; weight.value = null; expected.value = null; result.value = null; }
    async function submit() {
      if (!refText.value.trim() || !weight.value) { alert("请填单号和重量"); return; }
      try {
        result.value = await api("/api/weigh", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ kind: kind.value, ref: refText.value.trim(), weight: weight.value,
                                 expected: expected.value || null })
        });
        refText.value = ""; weight.value = null; expected.value = null;
        await load();
      } catch (e) { alert("过磅失败：" + e.message); }
    }
    function todayStr() { const d = new Date(); return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0"); }
    onMounted(load);
    return { kinds, kind, refText, weight, expected, result, rows, summary, hint, kindLabel, kindCount, switchKind, submit };
  }
};

/* ---------------- 格口水位 ---------------- */
const WaterView = {
  components: { OperationStandard },
  template: `
  <div>
    <h1>分拣格口水位 <OperationStandard kind="chute" /></h1>
    <div class="sub">颜色即状态，不用读字：绿=正常 黄=将满 红=爆格 紫=HOLD 疑难格</div>

    <div class="panel" style="margin-bottom:16px;background:linear-gradient(135deg,#0f172a,#1e293b);color:#e2e8f0;border:none">
      <div style="display:flex;gap:26px;flex-wrap:wrap;align-items:center">
        <div><div style="font-size:12px;opacity:.7">本波</div>
          <div style="font-size:26px;font-weight:800">{{ data.current }} / {{ data.capacity }} 件</div></div>
        <div><div style="font-size:12px;opacity:.7">实时吞吐</div>
          <div style="font-size:26px;font-weight:800;color:#22d3ee">{{ data.pph }} <span style="font-size:14px">件/小时</span></div></div>
        <div><div style="font-size:12px;opacity:.7">当前时间</div>
          <div style="font-size:26px;font-weight:800;font-variant-numeric:tabular-nums">{{ clock }}</div></div>
        <div style="margin-left:auto;font-size:13px;display:flex;align-items:center;gap:8px">
          <span style="width:8px;height:8px;border-radius:50%;background:#22c55e;display:inline-block"></span>
          已连接 · 每 5 秒刷新
        </div>
      </div>
    </div>

    <div class="panel" style="margin-bottom:16px">
      <div class="row">
        <b>分拣实时 件/小时 曲线</b>
        <span class="tag" :style="pphTag.style">{{ pphTag.text }}</span>
        <span class="sub" style="margin:0">实际 {{ data.pph }} · 目标 {{ data.pph_target }} · 近 60 分钟</span>
        <span v-if="canEdit" style="margin-left:auto;display:flex;gap:8px;align-items:center">
          <input v-model.number="targetInput" type="number" style="width:120px;padding:7px 10px;border:1px solid var(--line);border-radius:10px">
          <button class="btn" @click="saveTarget">保存目标</button>
        </span>
      </div>

      <div v-if="data.pph_status && data.pph_status !== 'ok'"
           :style="{marginTop:'10px',padding:'10px 12px',borderRadius:'12px',fontSize:'13px',
                    background: data.pph_status === 'low' ? '#fef2f2' : (data.pph_status === 'warn' ? '#fffbeb' : '#eff6ff'),
                    border: '1px solid ' + (data.pph_status === 'low' ? '#fecaca' : (data.pph_status === 'warn' ? '#fde68a' : '#bfdbfe')),
                    color: data.pph_status === 'low' ? '#b91c1c' : (data.pph_status === 'warn' ? '#b45309' : '#1d4ed8')}">
        {{ data.pph_advice }}：按每人 {{ data.pph_per_person }} 件/小时 估算，目标需要 {{ data.staff_suggest }} 人，
        当前节奏相当于 {{ data.staff_actual }} 人<template v-if="staffNow != null">，实际在岗 {{ staffNow }} 人</template>。
        <div v-if="needStaff > 0" class="kv" style="margin-top:8px">
          还差 {{ needStaff }} 人，到「人员排班」页可以选人通知。
        </div>
      </div>

      <div style="overflow-x:auto;margin-top:10px">
        <svg :width="W" :height="H" :viewBox="'0 0 ' + W + ' ' + H">
          <line :x1="46" :y1="targetY" :x2="W-16" :y2="targetY" stroke="#ef4444" stroke-dasharray="6 4" stroke-width="1.5"></line>
          <line :x1="46" :y1="warnY" :x2="W-16" :y2="warnY" stroke="#f59e0b" stroke-dasharray="4 4" stroke-width="1.2"></line>
          <polyline :points="pphPoints" fill="none" stroke="#10b981" stroke-width="2.4" stroke-linejoin="round"></polyline>
          <circle v-for="p in pphDots" :key="p.x" :cx="p.x" :cy="p.y" r="2.8" fill="#10b981"></circle>
          <text x="6" :y="targetY+4" font-size="10" fill="#ef4444">{{ data.pph_target }}</text>
          <text x="6" :y="warnY+4" font-size="10" fill="#f59e0b">{{ data.pph_warn }}</text>
          <text v-for="l in pphLabels" :key="l.x" :x="l.x" :y="H-6" font-size="9" fill="#8b93a7" text-anchor="middle">{{ l.t }}</text>
        </svg>
      </div>

      <div class="row" style="margin-top:8px">
        <span class="sub" style="margin:0">本波进度</span>
        <div style="flex:1;height:14px;border-radius:7px;background:#e2e8f0;overflow:hidden">
          <div class="barfill" :style="{width: Math.min(100, data.current / Math.max(1,data.capacity) * 100) + '%', height:'100%', background:'linear-gradient(90deg,#0891b2,#22d3ee)'}"></div>
        </div>
        <b>{{ Math.round((data.current || 0) / Math.max(1, data.capacity || 0) * 100) }}%</b>
        <span class="sub" style="margin:0">{{ data.current }} / {{ data.capacity }} 件</span>
      </div>
      <div class="sub" style="margin-top:6px">三线一眼定快慢：绿线在红线上=超前，贴着走=刚好，跌破黄线=落后要赶工</div>
    </div>

    <div class="row">
      <select v-model="zone" @change="load" style="padding:9px 14px;border:1px solid var(--line);border-radius:12px">
        <option value="">全部大区</option>
        <option v-for="z in data.zones" :key="z" :value="z">{{ z }}</option>
      </select>
      <span style="display:flex;gap:14px;font-size:12.5px;color:#4b5563;margin-left:8px">
        <span><i class="dot" style="background:#10b981"></i>正常</span>
        <span><i class="dot" style="background:#f59e0b"></i>将满</span>
        <span><i class="dot" style="background:#ef4444"></i>爆格</span>
        <span><i class="dot" style="background:#8b5cf6"></i>HOLD</span>
      </span>
      <span style="margin-left:auto;display:flex;gap:8px;align-items:center">
        <button class="btn" @click="enableNotify">{{ notifyState === 'inapp' ? '站内提醒已开' : '开启站内提醒' }}</button>
        <button class="btn" @click="demo(true)">填充模拟数据</button>
        <button class="btn" @click="demo(false)">清除模拟数据</button>
      </span>
    </div>

    <div style="display:flex;gap:16px;align-items:flex-start;flex-wrap:wrap">
      <div class="grid" style="flex:1;min-width:360px">
        <div class="tcard watercard" v-for="c in data.chutes" :key="c.code"
             :class="{selected: selected && selected.code === c.code}"
             :style="{borderColor: selected && selected.code === c.code ? colorOf(c) : '#eceff7'}"
             @click="selected = c">
          <div style="display:flex;align-items:center;gap:8px">
            <span class="statusdot" :class="{blink: c.level === 'alert'}" :style="{background: colorOf(c)}"></span>
            <b style="font-size:16px">{{ c.code }}</b>
            <span class="sub" style="margin:0">{{ c.route_name || c.route_no }} · {{ c.note }}</span>
            <span style="margin-left:auto;font-size:12px;color:#8b93a7">今日 {{ c.today }} 件</span>
          </div>
          <div style="margin-top:10px;display:flex;align-items:baseline;gap:6px">
            <b style="font-size:22px" :style="{color: colorOf(c)}">{{ c.current }}</b>
            <span style="color:#8b93a7;font-size:13px">/ {{ c.capacity }} 件</span>
            <span style="margin-left:auto;font-size:12px" :style="{color: colorOf(c)}">{{ labelOf(c) }}</span>
          </div>
          <div style="margin-top:8px;height:12px;border-radius:6px;background:#f1f5f9;overflow:hidden">
            <div class="barfill" :class="{blink: c.level === 'alert'}"
                 :style="{width: Math.min(100, c.pct * 100) + '%', background: colorOf(c)}"></div>
          </div>
        </div>
        <div v-if="!data.chutes || !data.chutes.length" class="tcard" style="text-align:center;color:#8b93a7">这个区没有格口</div>
      </div>

      <div class="panel" style="width:330px;flex:0 0 330px">
        <div class="row"><b>格口分析</b><span class="sub" style="margin:0">{{ selected ? selected.code + ' 号格口' : '点左侧格口查看' }}</span></div>
        <div v-if="selected">
          <div class="kv">状态：<b :style="{color: colorOf(selected)}">{{ labelOf(selected) }}</b></div>
          <div class="kv">水位：<b>{{ selected.current }} / {{ selected.capacity }} 件</b>（{{ Math.round(selected.pct * 100) }}%）</div>
          <div class="kv">今日累计：<b>{{ selected.today }} 件</b></div>
          <div class="kv">最近一小时：<b>{{ selected.pph }} 件</b>（约 {{ Math.round(selected.pph / 60) }} 件/分钟）</div>
          <div class="kv" v-if="selected.eta_minutes != null">按当前速度，约 <b>{{ selected.eta_minutes }} 分钟</b>后装满</div>
          <div class="kv" v-else-if="selected.current < selected.capacity">最近一小时没有新件进入</div>
          <div class="kv" v-if="selected.level === 'hold'" style="color:#7c3aed">
            这是 HOLD / 疑难格，件不参与正常发运，需要人工处理
          </div>
          <div style="margin-top:12px;padding:10px 12px;border-radius:12px;background:#f0f9ff;border:1px solid #bae6fd;font-size:12.5px;color:#0c4a6e">
            {{ advice(selected) }}
          </div>
        </div>
        <div v-else style="color:#8b93a7;font-size:13px;padding:12px 0">
          点左边的格口卡片，这里会显示它的水位、今日件数、最近一小时速度和预计装满时间。
        </div>
      </div>
    </div>

    <div class="panel" style="margin-top:16px">
      <b>格口满了怎么办</b>
      <div class="kv" style="margin-top:8px">1. <b>先换袋</b>：当前袋封包，同一个格口立刻用新袋继续接件（不用停线）</div>
      <div class="kv">2. <b>开第二个格口</b>：同一条路线件量长期偏大时，让分拣员把部分件改投备用格口</div>
      <div class="kv">3. <b>转 HOLD 区</b>：地址异常、面单破损的件不要占正常格口，转 99 号 HOLD 格</div>
      <div class="kv">4. <b>报主管</b>：连续两个班次都爆格，说明线路预估不准，需要调整格口分配</div>
      <div class="kv" style="color:#8b93a7">系统不会自动替人换袋或改投，只负责把“快满了”提前显示出来</div>
    </div>
  </div>`,
  setup() {
    const data = ref({ chutes: [], zones: [], current: 0, capacity: 0, pph: 0 });
    const W = 900, H = 200;
    const me = ref(null);
    const staffNow = ref(null);
    const scheduling = ref(false);
    const scheduleMsg = ref("");
    const needStaff = computed(() => {
      if (!data.value || data.value.pph_status === "ok" || data.value.pph_status === "high") return 0;
      const suggest = Number(data.value.staff_suggest || 0);
      const actual = Math.max(Number(data.value.staff_actual || 0), Number(staffNow.value || 0));
      return Math.max(0, suggest - actual);
    });
    async function autoSchedule() {
      scheduling.value = true;
      try {
        const r = await api("/api/schedule/auto", { method: "POST" });
        scheduleMsg.value = r.need === 0 ? (r.message || "当前人力够用")
          : ("已通知 " + (r.notified || []).join("、") + "（需 " + r.need + " 人）");
      } catch (e) { alert("调度失败：" + e.message); }
      finally { scheduling.value = false; }
    }
    const targetInput = ref(2400);
    const canEdit = computed(() => me.value && (me.value.role === "supervisor" || me.value.role === "admin"));

    const series = computed(() => data.value.pph_series || []);
    const maxY = computed(() => {
      const vals = series.value.map(x => x.pph);
      const top = Math.max(data.value.pph_target || 0, ...vals, 1);
      return Math.ceil(top * 1.2);
    });
    const yOf = (v) => H - 30 - (v / maxY.value) * (H - 60);
    const targetY = computed(() => yOf(data.value.pph_target || 0));
    const warnY = computed(() => yOf(data.value.pph_warn || 0));
    const pphDots = computed(() => {
      const n = series.value.length;
      if (!n) return [];
      const step = (W - 62) / Math.max(1, n - 1);
      return series.value.map((d, i) => ({ x: 46 + i * step, y: yOf(d.pph), t: d.t }));
    });
    const pphPoints = computed(() => pphDots.value.map(p => p.x + "," + p.y).join(" "));
    const pphLabels = computed(() => pphDots.value.filter((_, i) => i % 3 === 0));
    const pphTag = computed(() => {
      const st = data.value.pph_status;
      if (st === "low") return { text: "落后", style: { background: "#fef2f2", color: "#b91c1c" } };
      if (st === "warn") return { text: "略低", style: { background: "#fffbeb", color: "#b45309" } };
      if (st === "high") return { text: "超前", style: { background: "#eff6ff", color: "#1d4ed8" } };
      return { text: "达标", style: { background: "#ecfdf5", color: "#047857" } };
    });
    async function saveTarget() {
      try {
        await api("/api/water-level/target", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ target: targetInput.value, staff_now: staffNow.value == null ? undefined : staffNow.value })
        });
        await load();
        alert("目标已保存");
      } catch (e) { alert("保存失败：" + e.message); }
    }

    const zone = ref("");
    const clock = ref("");
    const selected = ref(null);

    const COLOR = { ok: "#10b981", warn: "#f59e0b", alert: "#ef4444", hold: "#8b5cf6" };
    const LABEL = { ok: "正常", warn: "将满", alert: "爆格", hold: "HOLD" };
    const colorOf = (c) => COLOR[c.level] || COLOR.ok;
    const labelOf = (c) => LABEL[c.level] || "正常";
    const advice = (c) => {
      if (c.level === "hold") return "HOLD 格的件先别发，等复核员确认大区后再转正常格口。";
      if (c.level === "alert") return "已经满了，立刻封包换袋；如果这条线经常满，建议开第二个格口。";
      if (c.level === "warn") return "接近满了，先把当前袋封掉，新袋提前准备好，别等爆格再换。";
      return "水位正常，按节奏继续。";
    };

    function tick() {
      const d = new Date();
      clock.value = [d.getHours(), d.getMinutes(), d.getSeconds()]
        .map(n => String(n).padStart(2, "0")).join(":");
    }
    async function load() {
      const prev = selected.value && selected.value.code;
      try {
        data.value = await api("/api/water-level" + (zone.value ? "?zone=" + encodeURIComponent(zone.value) : ""));
        if (prev) selected.value = (data.value.chutes || []).find(c => c.code === prev) || null;
        if (!selected.value && data.value.chutes && data.value.chutes.length) selected.value = data.value.chutes[0];
        targetInput.value = data.value.pph_target || targetInput.value;
        const full = (data.value.chutes || []).filter(c => Number(c.pct) >= 1).length;
        if (notifyState.value === "inapp" && (data.value.pph_status === "low" || full > 0)) {
          const KEY = "whs_water_msg_at";
          const last = Number(localStorage.getItem(KEY) || 0);
          if (Date.now() - last > 30 * 60 * 1000) {
            localStorage.setItem(KEY, String(Date.now()));
            api("/api/water-level/alert", { method: "POST" }).catch(() => {});
          }
        }
      } catch (e) {}
      try {
        const team = await api("/api/team");
        staffNow.value = team.online;
      } catch (e) { staffNow.value = null; }
    }
    const notifyState = ref("inapp");
    function enableNotify() {
      notifyState.value = "inapp";
      alert("站内提醒已开启：水位异常会写入站内消息，不再发送浏览器系统通知。");
    }
    async function demo(enabled) {
      try {
        await api("/api/water-level/demo", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled })
        });
        await load();
      } catch (e) { alert("操作失败：" + e.message); }
    }
    onMounted(async () => {
      tick(); setInterval(tick, 1000);
      try { me.value = await api("/api/auth/me"); window.__me = me.value; } catch (e) {}
      notifyState.value = "inapp";
      load(); setInterval(load, 5000);
    });
    return { data, zone, clock, selected, colorOf, labelOf, advice, demo,
             W, H, targetY, warnY, pphDots, pphPoints, pphLabels, pphTag,
             targetInput, staffNow, canEdit, saveTarget, notifyState, enableNotify,
             scheduling, scheduleMsg, needStaff, autoSchedule };
  }
};

/* ---------------- 工作台 ---------------- */
const DashboardView = {
  template: `
  <div>
    <h1>工作台</h1>
    <div class="sub">{{ dayText }} · 到件、待办、发运进度，一个页面看清今天要干的活</div>

    <div class="row" style="margin-bottom:14px">
      <span class="filter" :class="{on: dashTab === 'home'}" @click="dashTab = 'home'">今日工作台</span>
      <span v-if="isAdmin" class="filter" :class="{on: dashTab === 'flow'}" @click="dashTab = 'flow'">测试模式</span>
    </div>

    <div v-show="dashTab === 'home'">

    <div class="row" style="margin-bottom:14px">
      <button class="btn primary" :disabled="briefingBusy" @click="makeBriefing">{{ briefingBusy ? '生成中…' : '生成班前简报' }}</button>
      <span class="sub" style="margin:0">汇总今天到件、待办、异常、人力，可直接发到工作群</span>
    </div>

    <div v-if="briefText" class="modal-mask" @click.self="briefText = ''">
      <div class="modal-box" style="max-width:640px">
        <div class="row"><b>班前简报</b><span class="sub" style="margin-left:auto;margin:0">复制后直接发群</span></div>
        <pre style="white-space:pre-wrap;font-family:inherit;font-size:13.5px;line-height:1.9;background:#f8fbff;border:1px solid #eef2f8;border-radius:12px;padding:14px;margin-top:12px">{{ briefText }}</pre>
        <div class="row" style="margin-top:12px;justify-content:flex-end">
          <button class="btn primary" @click="copyBrief">复制</button>
          <button class="btn" @click="briefText = ''">关闭</button>
        </div>
      </div>
    </div>

    <div class="cards" style="margin-bottom:16px">
      <a class="card" href="#/docs-hub" style="text-decoration:none;color:inherit">
        <div class="k">今日到件</div><div class="v">{{ daily.arrived || 0 }}</div>
        <div class="ksub">看全部件 → 入库单</div></a>
      <div class="card">
        <div class="k">已暂存 / 自动放行</div><div class="v" style="color:#059669">{{ daily.stored || 0 }}</div>
        <div class="ksub">识别完整、待分拣</div></div>
      <a class="card" href="#/review" style="text-decoration:none;color:inherit">
        <div class="k">待复核</div><div class="v" style="color:#b45309">{{ todo.pending }}</div>
        <div class="ksub">今天新增 {{ daily.pending_review || 0 }} 件</div></a>
      <div class="card">
        <div class="k">今日发运</div><div class="v" style="color:#0ea5e9">{{ daily.shipped || 0 }}</div>
        <div class="ksub">按班次装车发走</div></div>
    </div>

    <div class="panel" style="margin-bottom:16px">
      <div class="row">
        <b>近 7 天到件与发运</b>
        <span class="sub" style="margin:0">蓝柱到件，绿柱发运，柱顶标数量</span>
        <span class="sub" style="margin-left:auto;margin:0">{{ daily.arrived || 0 }} / {{ daily.shipped || 0 }}（今天）</span>
      </div>
      <svg :width="chart.w" :height="chart.h" style="width:100%;max-width:1000px;margin-top:6px">
        <line v-for="t in chart.yTicks" :key="'y'+t.v" :x1="chart.padL" :y1="t.y" :x2="chart.w - 24" :y2="t.y"
              stroke="#eef2f8" stroke-width="1"></line>
        <text v-for="t in chart.yTicks" :key="'yt'+t.v" :x="chart.padL - 8" :y="t.y + 4" text-anchor="end"
              font-size="10" fill="#94a3b8">{{ t.v }}</text>
        <g v-for="d in chart.days" :key="d.label">
          <rect :x="d.x" :y="d.arrY" :width="chart.bw" :height="d.arrH" rx="4" fill="#0ea5e9"></rect>
          <rect :x="d.x + chart.bw + 4" :y="d.shipY" :width="chart.bw" :height="d.shipH" rx="4" fill="#10b981"></rect>
          <text :x="d.x + chart.bw / 2" :y="d.arrY - 6" text-anchor="middle" font-size="10"
                :fill="d.arr ? '#0369a1' : '#cbd5e1'">{{ d.arr }}</text>
          <text :x="d.x + chart.bw + 4 + chart.bw / 2" :y="d.shipY - 6" text-anchor="middle" font-size="10"
                :fill="d.ship ? '#047857' : '#cbd5e1'">{{ d.ship }}</text>
          <text :x="d.x + chart.bw + 2" :y="chart.h - 8" text-anchor="middle" font-size="10" fill="#8b93a7">{{ d.label }}</text>
        </g>
      </svg>
      <div style="display:flex;gap:16px;margin-top:4px;font-size:12px;color:#4b5563">
        <span><i style="display:inline-block;width:10px;height:3px;background:#0ea5e9;vertical-align:middle"></i> 到件</span>
        <span><i style="display:inline-block;width:10px;height:3px;background:#10b981;vertical-align:middle"></i> 发运</span>
        <span style="margin-left:auto;color:#8b93a7">待复核 {{ todo.pending }} 件 · 待入区 {{ todo.closed }} 包 · 待发运 {{ todo.staged }} 包</span>
      </div>
    </div>

    <div class="panel" style="margin-bottom:16px">
      <div class="row">
        <b>今天的活</b>
        <span class="sub" style="margin:0">按顺序走：复核 → 分拣 → 入区 → 发运</span>
        <span class="sub" style="margin-left:auto;margin:0">{{ roleHint }}</span>
      </div>
      <div class="grid" style="margin-top:12px">
        <div class="tcard">
          <div class="kv">① 待复核的件</div>
          <div style="font-size:26px;font-weight:800">{{ todo.pending }} 件</div>
          <a class="btn" style="display:inline-block;margin-top:8px;text-decoration:none" :href="isOperator ? '#/review' : '#/stats-hub?tab=exceptions'">
            {{ isOperator ? '去复核' : '看积压明细' }}
          </a>
        </div>
        <a class="tcard" href="#/sort" style="text-decoration:none;color:inherit">
          <div class="kv">② 待分拣的件</div>
          <div style="font-size:26px;font-weight:800">{{ todo.ready || 0 }} 件</div>
          <div class="sub" style="margin-top:6px">自动放行 + 复核通过，直接落格</div>
        </a>
        <div class="tcard">
          <div class="kv">③ 已封包待入区</div>
          <div style="font-size:26px;font-weight:800">{{ todo.closed }} 包</div>
          <a class="btn" style="display:inline-block;margin-top:8px;text-decoration:none" href="#/sort?tab=bag">
            {{ isOperator ? '去入区' : '查看入区进度' }}
          </a>
        </div>
        <div class="tcard">
          <div class="kv">④ 已入区待发运</div>
          <div style="font-size:26px;font-weight:800">{{ todo.staged }} 包</div>
          <a class="btn" style="display:inline-block;margin-top:8px;text-decoration:none" href="#/sort?tab=ship">
            {{ isOperator ? '去发运' : '查看发运计划' }}
          </a>
        </div>
      </div>
    </div>

    <div class="panel" style="margin-top:16px">
      <div class="row"><b>快捷操作</b><span class="sub" style="margin-left:auto;margin:0">常用入口</span></div>
      <div class="grid" style="margin-top:12px">
        <a class="tcard" href="#/review" style="text-decoration:none;color:inherit"><div class="kv">待复核 {{ todo.pending }} 件</div><b>去复核台</b></a>
        <a class="tcard" href="#/sort" style="text-decoration:none;color:inherit"><div class="kv">落格 · 集包 · 发运</div><b>去分拣台</b></a>
        <a class="tcard" href="#/recognition-hub?tab=lookup" style="text-decoration:none;color:inherit"><div class="kv">按单号/尾号/袋号</div><b>去查件</b></a>
        <a class="tcard" href="#/stats-hub" style="text-decoration:none;color:inherit"><div class="kv">异常与日志</div><b>看统计</b></a>
      </div>
    </div>

    <div v-if="recentDetail" class="modal-mask" @click.self="recentDetail = null">
      <div class="modal-box" style="max-width:820px">
        <div class="row">
          <b>{{ recentDetail.biz_no }}</b>
          <span class="tag">{{ statusText(recentDetail.status) }}</span>
          <span class="sub" style="margin-left:auto;margin:0">{{ recentDetail.carrier || '未判定' }}</span>
        </div>
        <div style="display:flex;gap:14px;margin-top:12px;align-items:flex-start;flex-wrap:wrap">
          <img v-if="recentDetail.image_path" :src="'/api/image?path=' + encodeURIComponent(recentDetail.image_path)"
               style="flex:0 0 340px;width:340px;height:250px;object-fit:contain;background:#0f172a;border-radius:10px">
          <div v-else class="galno" style="flex:0 0 340px;width:340px;height:250px">没有面单照片</div>
          <div style="flex:1;min-width:240px">
            <div class="detail-grid">
              <div class="dcell"><span>运单号</span><b>{{ recentDetail.biz_no || '-' }}</b></div>
              <div class="dcell"><span>段码</span><b>{{ recentDetail.segment || '-' }}</b></div>
              <div class="dcell"><span>状态</span><b>{{ statusText(recentDetail.status) }}</b></div>
              <div class="dcell"><span>暂存位</span><b>{{ recentDetail.shelf || '-' }}</b></div>
              <div class="dcell"><span>格口</span><b>{{ recentDetail.chute || '-' }}</b></div>
              <div class="dcell"><span>袋号</span><b>{{ recentDetail.bag_no || '-' }}</b></div>
            </div>
            <div class="kv" style="margin-top:8px">入库时间：{{ (recentDetail.created_at || '').replace('T',' ') }}</div>
          </div>
        </div>
        <div class="row" style="margin-top:12px;justify-content:flex-end">
          <button class="btn" @click="recentDetail = null">关闭</button>
        </div>
      </div>
    </div>

    <div style="display:flex;gap:16px;align-items:flex-start;flex-wrap:wrap">
      <div class="panel" style="flex:1;min-width:320px">
        <div class="row"><b>最近识别的件</b><span class="sub" style="margin:0">模拟流水线刚过的 6 件</span>
          <a class="sub" href="#/recognition-hub" style="margin-left:auto;margin:0;color:#1d4ed8;text-decoration:none">去识别与查件 →</a>
        </div>
        <div style="margin-top:8px">
          <a v-for="r in recent" :key="r.scan_id" :href="'#/recognition-hub?tab=lookup&kw=' + encodeURIComponent(r.biz_no)"
             style="display:flex;align-items:center;gap:10px;padding:8px 0;border-bottom:1px dashed #eceff7;text-decoration:none;color:inherit">
            <span :style="{width:'8px',height:'8px',borderRadius:'50%',flex:'0 0 8px',
                           background: r.status === 'stored' ? '#10b981' : '#f59e0b'}"></span>
            <span style="font-weight:600">{{ r.biz_no }}</span>
            <span class="sub" style="margin:0">段码 {{ (r.segment||'').slice(0,3) || '-' }}</span>
            <span style="margin-left:auto;font-size:12px;color:#8b93a7">{{ (r.created_at||'').slice(5,16) }}</span>
          </div>
          </a>
          <div v-if="!recent.length" style="color:#8b93a7;text-align:center;padding:14px">今天还没有识别记录</div>
        </div>
      </div>

      <div class="panel" style="flex:1;min-width:320px">
        <div class="row"><b>需要注意</b></div>
        <div style="margin-top:8px">
          <div class="kv">待定区积压：<b>{{ zone.count }} 件</b>
            <span v-if="zone.alert" style="color:#b91c1c">（超 48 小时 {{ zone.alert }} 件）</span></div>
          <div class="kv">已封包待入区：<b>{{ todo.closed }} 包</b></div>
          <div class="kv">已入区待发运：<b>{{ todo.staged }} 包</b></div>
          <div class="kv">今日驳回：<b>{{ rejected }}</b></div>
          <div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap">
            <a class="filter" href="#/stats-hub?tab=exceptions">看异常</a>
            <a class="filter" href="#/lookup">去查件</a>
          </div>
        </div>
      </div>
    </div>
    </div>

    <div v-if="dashTab === 'flow' && isAdmin">
      <component :is="'FlowDemoView'"></component>
    </div>
  </div>`,
  setup() {
    const dashTab = ref("home");
    const isAdmin = ref(false);
    const daily = ref({});
    const todo = ref({ pending: 0, closed: 0, staged: 0 });
    const recent = ref([]);
    const zone = ref({ count: 0, alert: 0 });
    const rejected = ref(0);
    const trend = ref([]);
    const agentActs = ref([]);
    const recentDetail = ref(null);
    const RECENT_STATUS = { stored: "已入库", pending_review: "待复核", rejected: "已驳回", sorted: "已落格", bagged: "已集包", staged: "已入区", shipped: "已发运" };
    const statusText = (s) => RECENT_STATUS[s] || s || "-";
    async function openRecent(r) {
      try { recentDetail.value = await api("/api/scans/" + r.scan_id); } catch (e) {}
    }
    const isOperator = (window.__me && window.__me.role) === "operator";
    const briefingBusy = ref(false);
    const briefText = ref("");
    async function makeBriefing() {
      briefingBusy.value = true;
      try {
        const r = await api("/api/agent/briefing", { method: "POST" });
        briefText.value = r.text || "";
      } catch (e) { alert("生成失败：" + e.message); }
      finally { briefingBusy.value = false; }
    }
    async function copyBrief() {
      try {
        await navigator.clipboard.writeText(briefText.value);
        alert("已复制");
      } catch (e) {
        const ta = document.createElement("textarea");
        ta.value = briefText.value; document.body.appendChild(ta); ta.select(); document.execCommand("copy");
        ta.remove(); alert("已复制");
      }
    }
    const roleHint = isOperator ? "" : "主管视角：看积压、盯进度、处理升级";
    const chart = computed(() => {
      const w = 1000, h = 260, padL = 46, padB = 34, padT = 22;
      const max = Math.max(1, ...trend.value.map(d => Math.max(d.arrived, d.shipped)));
      const n = Math.max(1, trend.value.length);
      const step = (w - padL - 30) / n;
      const bw = Math.min(26, step * 0.28);
      const base = h - padB;
      const scale = (base - padT) / max;
      const yTicks = [max, Math.round(max / 2), 0].map(v => ({ v, y: base - v * scale }));
      const days = trend.value.map((d, i) => {
        const x = padL + i * step + step * 0.16;
        return { x, label: d.date.slice(5), arr: d.arrived, ship: d.shipped,
                 arrY: base - d.arrived * scale, arrH: Math.max(1, d.arrived * scale),
                 shipY: base - d.shipped * scale, shipH: Math.max(1, d.shipped * scale) };
      });
      return { w, h, padL, base, scale, bw, yTicks, days };
    });
    async function loadTrend() {
      const out = [];
      const now = new Date();
      for (let i = 6; i >= 0; i--) {
        const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() - i);
        const s2 = d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
        try {
          const r = await api("/api/stats/daily?date=" + s2);
          out.push({ date: s2, arrived: r.arrived || 0, shipped: r.shipped || 0 });
        } catch (e) { out.push({ date: s2, arrived: 0, shipped: 0 }); }
      }
      trend.value = out;
    }
    const now = new Date();
    const week = ["日", "一", "二", "三", "四", "五", "六"][now.getDay()];
    const dayText = now.getFullYear() + " 年 " + (now.getMonth() + 1) + " 月 " + now.getDate() + " 日 星期" + week;

    async function load() {
      try { daily.value = await api("/api/stats/daily"); } catch (e) { daily.value = {}; }
      try {
        const [p, c, s, ready] = await Promise.all([
          api("/api/scans?status=pending_review&limit=200"),
          api("/api/bags?status=closed"),
          api("/api/bags?status=staged"),
          api("/api/scans?status=stored&stage=ready_sort&limit=500")
        ]);
        todo.value = { pending: p.length, closed: c.length, staged: s.length, ready: ready.length };
      } catch (e) {}
      try { recent.value = await api("/api/monitor/recent-scans?limit=6"); } catch (e) { recent.value = []; }
      try { agentActs.value = (await api("/api/agent/activity?limit=6")).items || []; } catch (e) { agentActs.value = []; }
      try { zone.value = await api("/api/stats/pending-zone"); } catch (e) {}
      try {
        const rej = await api("/api/scans?status=rejected&limit=200");
        rejected.value = rej.length;
      } catch (e) {}
    }
    onMounted(async () => {
      try {
        const me = await api("/api/auth/me");
        window.__me = me;
        isAdmin.value = me.role === "admin";
      } catch (e) {}
      load(); loadTrend();
    });
    return { dashTab, isAdmin, daily, todo, dayText, recent, zone, rejected, trend, chart, agentActs, cnUser, isOperator, roleHint,
             recentDetail, statusText, openRecent,
             briefingBusy, briefText, makeBriefing, copyBrief };
  }
};

/* ---------------- 识别演示 ---------------- */
const DemoView = {
  template: `
  <div>
    <h1>图片识别</h1>
    <div class="sub">上传一张面单或一段视频，现场看检测、条码、OCR 怎么读</div>



    <div class="panel" style="margin-bottom:16px">
      <div class="row">
        <button class="btn primary" @click="pick">选择面单图片</button>
        <button class="btn" v-if="preview" @click="reset">重来</button>
        <button class="btn" @click="pickBatch" :disabled="batchBusy">{{ batchBusy ? '批量识别中…' : '批量识别（最多 12 张）' }}</button>
        <input ref="file" type="file" accept="image/*" style="display:none" @change="onFile">
        <input ref="batchInput" type="file" accept="image/*" multiple style="display:none" @change="onBatch">
        <span class="sub" style="margin:0">清晰件约 1 秒；读不全的自动补第二遍，最多 3 秒</span>
      </div>
    </div>

    <div v-if="batchItems.length" class="panel" style="margin-bottom:16px">
      <div class="row">
        <b>批量结果</b>
        <span class="tag">{{ batchItems.length }} 张</span>
        <span class="sub" style="margin-left:auto;margin:0">{{ batchMeta }}</span>
      </div>
      <table style="margin-top:10px">
        <thead><tr><th>#</th><th>运单号</th><th>段码</th><th>收件人</th><th>识别遍数</th><th>状态</th></tr></thead>
        <tbody>
          <tr v-for="(b, i) in batchItems" :key="i">
            <td>{{ i + 1 }}</td>
            <td>{{ b.biz_no || '-' }}</td>
            <td>{{ b.segment || '-' }}</td>
            <td>{{ b.receiver || '-' }}</td>
            <td>{{ b.passes || '-' }}</td>
            <td><span v-if="b.ok" style="color:#059669">成功</span><span v-else style="color:#b91c1c">{{ b.error }}</span></td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="!preview && !batchItems.length" style="display:flex;gap:16px;align-items:flex-start;flex-wrap:wrap">
      <div class="panel" style="flex:1;min-width:340px">
        <b>系统怎么读这张面单</b>
        <div class="step done"><span class="sdot"></span>目标检测：找出条码、运单号、段码的位置</div>
        <div class="step done"><span class="sdot"></span>条码解码：优先读条码，失败再读单号框</div>
        <div class="step done"><span class="sdot"></span>文字识别：读出地址、电话、收件人</div>
        <div class="step done"><span class="sdot"></span>校验：单号格式、段码归属、条码与 OCR 是否一致</div>
        <div class="kv" style="margin-top:10px;color:#94a3b8">读不全的件不会自动放行，会进复核台由人确认。</div>
      </div>
      <div class="panel" style="flex:1;min-width:340px">
        <div class="row"><b>最近识别的件</b><span class="sub" style="margin-left:auto;margin:0">流水线刚过的</span></div>
        <a v-for="r in recent" :key="r.scan_id" :href="'#/recognition-hub?tab=lookup&kw=' + encodeURIComponent(r.biz_no)"
           style="display:flex;align-items:center;gap:10px;padding:7px 0;border-bottom:1px dashed #eef2f8;text-decoration:none;color:inherit">
          <span :style="{width:'8px',height:'8px',borderRadius:'50%',flex:'0 0 8px',background: r.status==='stored' ? '#10b981' : '#f59e0b'}"></span>
          <span style="font-weight:600">{{ r.biz_no }}</span>
          <span class="sub" style="margin:0">段码 {{ r.segment || '-' }}</span>
          <span style="margin-left:auto;font-size:12px;color:#8b93a7">{{ (r.created_at||'').slice(5,16) }} →</span>
        </a>
        <div v-if="!recent.length" style="color:#8b93a7;text-align:center;padding:20px">还没有识别记录</div>
      </div>
    </div>

    <div v-if="preview" style="display:flex;gap:16px;align-items:flex-start;flex-wrap:wrap">
      <div class="panel" style="flex:0 0 470px">
        <div style="position:relative;background:#0f172a;border-radius:12px;overflow:hidden">
          <img :src="preview" style="width:100%;display:block;cursor:zoom-in" @click="zoom = preview">
          <div v-for="b in boxes" :key="b.key" class="rbox" :style="b.style">
            <span class="rtag">{{ b.label }} {{ b.value }}</span>
          </div>
          <div v-if="busy" class="scanline"></div>
        </div>
      </div>

      <div class="panel" style="flex:1;min-width:320px">
        <div class="step" v-for="(s, i) in steps" :key="s"
             :class="{done: i < step, now: i === step && busy}">
          <span class="sdot"></span>{{ s }}
          <span v-if="i < step" class="sok">✓</span>
        </div>

        <div v-if="result" style="margin-top:14px">
          <div class="row"><b>识别结果</b><span class="sub" style="margin:0">耗时 {{ result.latency_ms }} 毫秒</span></div>
          <div class="sug-fields">
            <span class="chip" v-for="f in fields" :key="f.label"><b>{{ f.label }}</b>{{ f.value }}</span>
          </div>
          <div class="kv" style="margin-top:6px">目标检测 检出 <b>{{ detectCount }}</b> 个目标：{{ detectSummary }} · 检测耗时 {{ detectMs }} 毫秒</div>
          <div v-if="slowNote" class="kv" style="color:#b45309">{{ slowNote }}</div>
          <div style="margin-top:10px">
          <b style="font-size:13px">识别依据</b>
          <div v-for="(c, i) in checkList" :key="i" class="chk" :class="{bad: !c.ok}">
            <span class="mark">{{ c.ok ? '✓' : '✗' }}</span>
            <b>{{ c.name }}</b>
            <span class="cdesc">{{ c.desc }}</span>
          </div>
        </div>
        <div v-if="missing.length" style="margin-top:10px;background:#fffbeb;border:1px solid #fde68a;border-radius:10px;padding:8px 10px">
          <b style="color:#b45309;font-size:13px">识别不全说明</b>
          <div v-for="(m, i) in missing" :key="i" class="kv" style="margin-top:4px">{{ m }}</div>
        </div>
        </div>
        <div v-else-if="!busy" style="color:#8b93a7;font-size:13px;margin-top:10px">选一张图开始</div>
      </div>
    </div>

    <div v-if="zoom" class="modal-mask" @click.self="zoom = ''">
    <div class="modal-box" style="max-width:900px">
      <img :src="zoom" style="width:100%;border-radius:10px">
      <div class="row" style="margin-top:10px;justify-content:flex-end">
        <button class="btn" @click="zoom = ''">关闭</button>
      </div>
    </div>
    </div>
  </div>`,
  setup() {
    const file = ref(null);
    const recent = ref([]);
    const zoom = ref("");
    const batchInput = ref(null);
    const batchItems = ref([]);
    const batchMeta = ref("");
    const batchBusy = ref(false);
    const preview = ref("");
    const result = ref(null);
    const busy = ref(false);
    const step = ref(0);
    let timer = null;
    const steps = ["图像预处理", "目标检测", "条码解码", "OCR 识别", "段码校验", "生成结果"];
    const LBL = { biz_no: "运单号", segment: "段码", receiver: "收件人", phone: "电话", carrier: "承运商", doc_date: "日期" };

    const fields = computed(() => {
      if (!result.value) return [];
      const h = (result.value.result || {}).header || {};
      return Object.keys(h).filter(k => h[k] && h[k].value).map(k => ({ label: LBL[k] || k, value: h[k].value }));
    });
    const checks = computed(() => {
      if (!result.value) return [];
      return ((result.value.result || {}).checks || [])
        .filter(c => c && c.rule && c.key !== undefined || (c && c.rule))
        .slice(0, 6)
        .map(c => (c.ok === false ? "✗ " : "✓ ") + (c.msg || c.rule));
    });
    const RULE_CN = {
      biz_no_found: ["运单号", "没有识别到运单号，可能被遮挡、反光或条码损坏"],
      segment_found: ["段码", "没有识别到段码"],
      segment_from_crop: ["段码来源", "段码来自裁框识别，可能不完整"],
      segment_short: ["段码完整性", "尾段可能被截断"],
      segment_ambiguous: ["段码歧义", "识别到多个候选，需复核"],
      phone_found: ["电话", "没有识别到电话，可能打码或模糊"],
      receiver_found: ["收件人", "没有识别到收件人"],
      image_sharp: ["图片清晰度", "整图偏糊，影响识别率"],
      segment_sharp: ["段码清晰度", "段码区域偏糊"],
      barcode_vs_ocr: ["条码与 OCR", "两边读数不一致"],
      biz_no_complete: ["单号完整性", "字母单号位数不足，可能被截断"]
    };
    const checkList = computed(() => ((result.value && result.value.result.checks) || [])
      .filter(c => c && c.rule)
      .map(c => {
        const cn = RULE_CN[c.rule] || [c.rule, c.msg || ""];
        return { ok: c.ok !== false, name: cn[0], desc: cn[1] };
      }));
    const detectCount = computed(() => ((result.value && result.value.result.detections) || []).length);
    const detectMs = computed(() => ((result.value && result.value.result.timings) || {}).detect_ms || 0);
    const detectSummary = computed(() => {
      const rows = (result.value && result.value.result.detections) || [];
      const c = {};
      rows.forEach(d => { c[d.cls] = (c[d.cls] || 0) + 1; });
      const cn = { TrackingNumber: "运单号", Barcode: "条码", SegmentCode: "段码" };
      return Object.keys(c).map(k => (cn[k] || k) + " " + c[k]).join("、") || "无";
    });
    const slowNote = computed(() => {
      if (!result.value) return "";
      const ms = result.value.latency_ms || 0;
      const passes = ((result.value.result.timings) || {}).ocr_passes || 1;
      if (ms < 8000) return "";
      return "这张图识别用了 " + Math.round(ms / 1000) + " 秒：走了 " + passes + " 遍全页 OCR（防倒置），耗时主要在 OCR，不在 目标检测。";
    });
    const missing = computed(() => {
      if (!result.value) return [];
      const h = (result.value.result.header) || {};
      const out = [];
      if (!h.biz_no || !h.biz_no.value) out.push("运单号没读到：可能被胶带/反光遮挡，或条码破损。");
      if (!h.segment || !h.segment.value) out.push("段码没读到：段码区可能偏糊或被挡住。");
      else if (String(h.segment.value).split("-").length < 3) out.push("段码不完整：只读到 " + h.segment.value + "，尾段可能被截断。");
      if (!h.phone || !h.phone.value) out.push("电话没读到：可能是打码号码或字太小。");
      if (!h.receiver || !h.receiver.value) out.push("收件人没读到：名字区域可能模糊。");
      return out;
    });
    const boxes = computed(() => {
      if (!result.value) return [];
      const h = (result.value.result || {}).header || {};
      const W = result.value.width || 1, H = result.value.height || 1;
      return Object.keys(h).filter(k => h[k] && Array.isArray(h[k].box) && h[k].box.length === 4)
        .map(k => {
          const b = h[k].box;
          return { key: k, label: LBL[k] || k, value: h[k].value || "",
                   style: { left: (b[0] / W * 100) + "%", top: (b[1] / H * 100) + "%",
                            width: ((b[2] - b[0]) / W * 100) + "%", height: ((b[3] - b[1]) / H * 100) + "%" } };
        });
    });

    onMounted(async () => {
      try { recent.value = await api("/api/monitor/recent-scans?limit=6"); } catch (e) {}
    });
    function pick() { file.value && file.value.click(); }
    function pickBatch() { batchInput.value && batchInput.value.click(); }
    async function onBatch(ev) {
      const files = Array.from(ev.target.files || []).slice(0, 12);
      ev.target.value = "";
      if (!files.length) return;
      batchBusy.value = true;
      batchItems.value = [];
      batchMeta.value = "上传中…";
      try {
        const urls = [];
        for (const f of files) {
          const raw = await new Promise((res, rej) => {
            const fr = new FileReader(); fr.onload = () => res(fr.result); fr.onerror = rej; fr.readAsDataURL(f);
          });
          urls.push(await new Promise((res) => {
            const img = new Image();
            img.onload = () => {
              const scale = Math.min(1, 1600 / Math.max(img.width, img.height));
              const cv = document.createElement("canvas");
              cv.width = Math.round(img.width * scale);
              cv.height = Math.round(img.height * scale);
              cv.getContext("2d").drawImage(img, 0, 0, cv.width, cv.height);
              res(cv.toDataURL("image/jpeg", 0.88));
            };
            img.onerror = () => res(raw);
            img.src = raw;
          }));
        }
        const r = await api("/api/recognize/batch", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ images: urls, mode: "auto" })
        });
        batchItems.value = r.items || [];
        batchMeta.value = r.count + " 张 / " + (r.elapsed_ms / 1000).toFixed(1) + " 秒 · 约 " +
          (r.per_hour / 1000).toFixed(1) + " 千件/小时";
      } catch (e) { alert("批量识别失败：" + e.message); }
      finally { batchBusy.value = false; }
    }
    function reset() { preview.value = ""; result.value = null; step.value = 0; busy.value = false; }

    // 页面打开时先跑一张 1x1 图，把模型预热，演示时就不用等 10 秒
    onMounted(() => {
      const tiny = "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AVN//2Q==";
      fetch("/api/recognize/preview", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ image: tiny, mode: "auto" })
      }).catch(() => {});
    });

    async function onFile(ev) {
      const f = ev.target.files && ev.target.files[0];
      ev.target.value = "";
      if (!f) return;
      const rawUrl = await new Promise((res, rej) => {
        const fr = new FileReader(); fr.onload = () => res(fr.result); fr.onerror = rej; fr.readAsDataURL(f);
      });
      // 压缩到最长边 1100，识别更快、演示不等太久
      const dataUrl = await new Promise((res) => {
        const img = new Image();
        img.onload = () => {
          const scale = Math.min(1, 1600 / Math.max(img.width, img.height));
          const cv = document.createElement("canvas");
          cv.width = Math.round(img.width * scale);
          cv.height = Math.round(img.height * scale);
          cv.getContext("2d").drawImage(img, 0, 0, cv.width, cv.height);
          res(cv.toDataURL("image/jpeg", 0.85));
        };
        img.onerror = () => res(rawUrl);
        img.src = rawUrl;
      });
      preview.value = dataUrl;
      result.value = null;
      busy.value = true;
      step.value = 0;
      timer = setInterval(() => { if (step.value < steps.length - 1) step.value += 1; }, 600);
      try {
        const r = await api("/api/recognize/preview", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ image: dataUrl, mode: "auto" })
        });
        result.value = r;
        step.value = steps.length;
      } catch (e) {
        alert("识别失败：" + e.message);
      } finally {
        busy.value = false;
        if (timer) { clearInterval(timer); timer = null; }
      }
    }

    return { file, recent, preview, zoom, result, busy, step, steps, fields, checks, checkList, missing,
             boxes, pick, reset, onFile, detectCount, detectMs, detectSummary, slowNote,
             batchInput, batchItems, batchMeta, batchBusy, pickBatch, onBatch };
  }
};

/* ---------------- 查件 ---------------- */
const LookupView = {
  template: `
  <div>
    <h1>查件</h1>
    <div class="sub">运单号、手机尾号、袋号都能查，输几位就行</div>

    <div class="panel" style="margin-bottom:16px">
      <div class="row">
        <input v-model="kw" placeholder="运单号 / 手机尾号 / 袋号，比如 0580、261128-XN-1"
               style="flex:1;padding:11px 16px;border:1px solid var(--line);border-radius:12px;font-size:14px"
               @keyup.enter="search">
        <button class="btn primary" @click="search">查询</button>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px;align-items:center">
        <span class="sub" style="margin:0">试一下：</span>
        <span class="filter" v-for="e in examples" :key="e" @click="quick(e)">{{ e }}</span>
        <template v-if="history.length">
          <span class="sub" style="margin:0 0 0 12px">最近查过：</span>
          <span class="hist" v-for="(h, i) in history" :key="h">
            <span @click="quick(h)">{{ h }}</span>
            <b class="hx" title="删除" @click.stop="removeHistory(i)">×</b>
          </span>
          <button class="btn" style="padding:3px 10px;font-size:12px" @click="clearHistory">清空</button>
        </template>
      </div>
      <div v-if="err" style="color:#b91c1c;font-size:13px;margin-top:8px">{{ err }}</div>
    </div>

    <div v-if="rows.length" style="display:flex;gap:16px;align-items:flex-start">
      <div style="flex:0 0 380px">
        <div class="panel" style="margin-bottom:10px;padding:12px">
          <div style="display:flex;align-items:center"><b>查询结果</b>
            <span class="tag" style="margin-left:6px">{{ rows.length }} 条</span></div>
          <div class="kv" style="margin-top:6px">{{ summaryText }}</div>
          <div v-if="history.length" style="margin-top:8px;display:flex;gap:6px;flex-wrap:wrap">
            <span class="sub" style="margin:0">最近：</span>
            <span class="qchip" v-for="h in history.slice(0,3)" :key="h" @click="quick(h)">{{ h }}</span>
          </div>
        </div>
        <div class="tcard" v-if="detail" style="margin-top:10px">
          <div class="row" style="margin-bottom:8px">
            <b>{{ detail.biz_no }}</b>
            <span class="tag" :style="{background: statusStyle(detail.status).bg, color: statusStyle(detail.status).fg}">{{ statusCn[detail.status] || detail.status }}</span>
            <span v-if="detail.enrich_status === 'pending'" class="tag" style="background:#eff6ff;color:#1d4ed8">字段待补全</span>
            <span v-else-if="detail.enrich_status === 'failed'" class="tag" style="background:#fef2f2;color:#b91c1c">字段补全失败</span>
            <button v-if="!enriching && (!detail.receiver || !detail.phone || detail.enrich_status === 'pending' || detail.enrich_status === 'failed')"
                    class="btn" style="margin-left:auto;padding:3px 8px;font-size:12px"
                    @click="enrichDetail(detail)">补充读取</button>
            <span v-else-if="enriching" class="sub" style="margin-left:auto;margin:0">补充中…</span>
          </div>
          <img v-if="detail.image_path" :src="'/api/image?path=' + encodeURIComponent(detail.image_path)"
               @click="viewImage(detail)"
               style="width:100%;height:150px;object-fit:contain;background:#0f172a;border-radius:10px;cursor:zoom-in">
          <div class="detail-grid">
            <div class="dcell"><span>收件人</span><b>{{ detail.receiver || '-' }}</b></div>
            <div class="dcell"><span>电话</span><b>{{ detail.phone || '-' }}</b></div>
            <div class="dcell"><span>段码</span><b>{{ detail.segment || '-' }}</b></div>
            <div class="dcell"><span>承运商</span><b>{{ detail.carrier || '未判定' }}</b></div>
            <div class="dcell"><span>状态</span><b>{{ statusCn[detail.status] || detail.status }}</b></div>
            <div class="dcell"><span>环节</span><b>{{ detail.stage || '-' }}</b></div>
            <div class="dcell"><span>暂存位</span><b>{{ detail.shelf || '-' }}</b></div>
            <div class="dcell"><span>格口</span><b>{{ detail.chute || '-' }}</b></div>
            <div class="dcell"><span>袋号</span><b>{{ detail.bag_no || '-' }}</b></div>
            <div class="dcell"><span>重量</span><b>{{ detail.weight_kg == null ? '-' : detail.weight_kg + ' kg' }}</b></div>
            <div class="dcell"><span>入库</span><b>{{ (detail.created_at||'').replace('T',' ').slice(5,16) }}</b></div>
            <div class="dcell"><span>取件码</span><b>{{ detail.pickup_code || '-' }}</b></div>
          </div>
          <div v-if="detail.address" class="kv" style="margin-top:6px">地址：{{ detail.address }}</div>
          <div v-if="detail.note" class="kv" style="margin-top:6px;color:#b45309">{{ detail.note }}</div>
        </div>

        <div v-for="r in rows" :key="r.scan_id" class="tcard" @click="openTrack(r)"
             :style="{cursor:'pointer', marginBottom:'10px', borderColor: track && track.biz_no === r.biz_no ? '#0ea5e9' : '#eceff7'}">
          <div style="display:flex;gap:10px">
            <img v-if="r.image_path" :src="'/api/image?path=' + encodeURIComponent(r.image_path)"
                 style="width:74px;height:74px;object-fit:cover;border-radius:8px;border:1px solid var(--line)">
            <div style="min-width:0">
              <div style="display:flex;align-items:center;gap:6px">
                <b>{{ r.biz_no }}</b>
                <span class="tag" :style="{background: statusStyle(r.status).bg, color: statusStyle(r.status).fg}">{{ statusCn[r.status] || r.status }}</span>
              </div>
              <div style="font-size:12px;color:#8b93a7;margin-top:4px">{{ r.receiver || '-' }} · {{ (r.created_at||'').slice(5,16) }}</div>
              <div style="font-size:12px;color:#4b5563;margin-top:2px">段码 {{ r.segment || '-' }}</div>
            </div>
          </div>
        </div>
      </div>

      <div class="panel" style="flex:1;min-width:0">
        <div v-if="track">
          <div class="row" style="flex-wrap:wrap">
            <b>{{ track.biz_no }}</b>
            <span class="tag">{{ statusCn[track.status] || track.status }}</span>
            <span class="sub" style="margin:0">当前位置：{{ track.where }}</span>
            <span class="sub" style="margin-left:auto;margin:0">{{ track.zone || '' }}</span>
          </div>

          <svg width="660" height="120" style="margin-top:14px;max-width:100%">
            <line v-for="(n, i) in flowNodes.slice(0, -1)" :key="'l'+i"
                  :x1="40 + i * 116" y1="40" :x2="40 + (i + 1) * 116" y2="40"
                  :stroke="i < track.step ? '#0ea5e9' : '#e2e8f0'"
                  :stroke-width="i < track.step ? 5 : 2"></line>
            <g v-for="(n, i) in flowNodes" :key="n">
              <circle v-if="i === track.step" :cx="40 + i * 116" cy="40" r="20"
                      fill="#0ea5e9" opacity="0.18"></circle>
              <circle :cx="40 + i * 116" cy="40" :r="i === track.step ? 13 : 11"
                      :fill="i < track.step ? '#bae6fd' : (i === track.step ? '#0ea5e9' : '#fff')"
                      :stroke="i <= track.step ? '#0ea5e9' : '#cbd5e1'" :stroke-width="i === track.step ? 3 : 2"></circle>
              <text :x="40 + i * 116" y="40" text-anchor="middle" dy="4" font-size="10"
                    :fill="i === track.step ? '#fff' : (i < track.step ? '#0369a1' : '#94a3b8')">{{ i + 1 }}</text>
              <text :x="40 + i * 116" y="80" text-anchor="middle" font-size="12"
                    :font-weight="i === track.step ? 700 : 400"
                    :fill="i <= track.step ? '#0f172a' : '#94a3b8'">{{ n }}</text>
            </g>
          </svg>

          <svg viewBox="0 0 720 300" style="width:100%;margin-top:10px;background:#f8fbff;border:1px solid var(--line);border-radius:12px">
            <defs><pattern id="grid2" width="24" height="24" patternUnits="userSpaceOnUse">
              <path d="M24 0H0V24" fill="none" stroke="#e8f0fa"></path>
            </pattern></defs>
            <rect width="720" height="300" fill="url(#grid2)"></rect>
            <text x="20" y="26" font-size="13" fill="#0f172a">运单号 {{ track.biz_no }}</text>
            <text x="20" y="48" font-size="12" fill="#64748b">目的大区 {{ track.zone || '未映射' }}<template v-if="track.destination"> · {{ track.destination.name }}</template></text>
            <line v-if="destNode" x1="360" y1="258" :x2="destNode.x + 27" :y2="destNode.y + 13"
                  stroke="#0ea5e9" stroke-width="2" class="flowline"></line>
            <g v-for="z in zoneNodes" :key="z.route" @click="loadZone(z.route)" style="cursor:pointer">
              <circle v-if="z.route === selectedZone" :cx="z.x + 27" :cy="z.y + 13" r="26"
                      fill="#10b981" opacity="0.18" class="pulse"></circle>
              <rect :x="z.x" :y="z.y" width="54" height="26" rx="8" class="znode"
                    :fill="z.route === selectedZone ? '#10b981' : (z.route === destRoute ? '#0ea5e9' : '#fff')"
                    :stroke="z.route === selectedZone ? '#10b981' : (z.route === destRoute ? '#0ea5e9' : '#cbd5e1')"
                    :stroke-width="z.route === selectedZone ? 2.5 : 1.5"></rect>
              <text :x="z.x + 27" :y="z.y + 17" text-anchor="middle" font-size="12"
                    :font-weight="z.route === selectedZone ? 700 : 400"
                    :fill="(z.route === selectedZone || z.route === destRoute) ? '#fff' : '#64748b'">{{ z.label }}</text>
            </g>
            <circle cx="360" cy="258" r="16" fill="#1d4ed8" opacity="0.15" class="pulse"></circle>
            <circle cx="360" cy="258" r="9" fill="#1d4ed8"></circle>
            <text x="360" y="282" text-anchor="middle" font-size="12" fill="#1d4ed8">仓库</text>
            <text v-if="destNode" :x="destNode.x + 27" :y="destNode.y - 8" text-anchor="middle"
                  font-size="12" fill="#0e7490">{{ track.destination.name }}</text>
            <text v-else x="360" y="270" text-anchor="middle" font-size="12" fill="#94a3b8">大区未映射</text>
          </svg>

          <div v-if="zoneInfo" class="kv" style="background:#f0f9ff;border:1px solid #bae6fd;border-radius:10px;padding:8px 10px;margin-top:8px">
            <b>{{ zoneInfo.zone }}</b>：{{ zoneInfo.provinces }} · 在库 {{ zoneInfo.bags }} 袋 {{ zoneInfo.parcels }} 件 · 今日发运 {{ zoneInfo.today_shipped }} 袋
          </div>
          <div class="kv" v-if="track.bag_no">袋号：{{ track.bag_no }}　<span v-if="track.zone">大区 {{ track.zone }}</span></div>
          <div class="kv" v-if="track.slot">入区货位：{{ track.slot }}</div>

          <table style="margin-top:10px">
            <thead><tr><th>时间</th><th>环节</th></tr></thead>
            <tbody>
              <tr v-for="e in track.events" :key="e.at + e.name"><td>{{ e.at }}</td><td>{{ e.name }}</td></tr>
              <tr v-if="!track.events.length"><td colspan="2" style="text-align:center;color:#8b93a7">还没有流转记录</td></tr>
            </tbody>
          </table>
        </div>
        <div v-else style="color:#8b93a7;text-align:center;padding:40px">点左侧的件查看轨迹</div>
      </div>
    </div>

    <div v-else-if="searched && !err" class="panel" style="text-align:center;color:#8b93a7;padding:40px">
      没有查到匹配的件，换个关键词试试（运单号后几位、手机尾号、袋号都可以）
    </div>

    <div v-if="preview" class="modal-mask" @click.self="preview = ''">
      <div class="modal-box" style="max-width:900px">
        <img :src="preview" style="width:100%;border-radius:10px">
        <div class="row" style="margin-top:10px;justify-content:flex-end">
          <button class="btn" @click="openPreview">新窗口打开</button>
          <button class="btn" @click="preview = ''">关闭</button>
        </div>
      </div>
    </div>
  </div>`,
  setup() {
    const KEY = "whs_lookup_history";
    const kw = ref("");
    const rows = ref([]);
    const err = ref("");
    const searched = ref(false);
    const history = ref([]);
    const examples = ["0580", "673216", "261128-XN-1"];
    const statusCn = { pending_review: "待复核", stored: "暂存", sorted: "已落格", bagged: "已集包",
                       staged: "已入区", shipped: "已发运", rejected: "已驳回", picked_up: "已出库" };

    try {
      const saved = JSON.parse(localStorage.getItem(KEY) || "[]");
      if (Array.isArray(saved)) history.value = saved;
    } catch (e) {}

    function remember(q) {
      history.value = [q].concat(history.value.filter(x => x !== q)).slice(0, 5);
      try { localStorage.setItem(KEY, JSON.stringify(history.value)); } catch (e) {}
    }

    const preview = ref("");
    const detail = ref(null);
    async function openDetail(t) {
      try { detail.value = await api("/api/scans/" + t.scan_id); }
      catch (e) { alert("读详情失败：" + e.message); }
    }
    const enriching = ref(false);
    async function enrichDetail(t) {
      if (!t || enriching.value) return;
      enriching.value = true;
      try {
        await api("/api/scans/" + t.scan_id + "/enrich", { method: "POST" });
        const fresh = await api("/api/scans/" + t.scan_id);
        detail.value = fresh;
        const i = rows.value.findIndex(r => r.scan_id === t.scan_id);
        if (i >= 0) {
          rows.value[i] = Object.assign({}, rows.value[i], {
            receiver: fresh.receiver, phone: fresh.phone,
            carrier: fresh.carrier, segment: fresh.segment
          });
        }
      } catch (e) { alert("补充读取失败：" + e.message); }
      finally { enriching.value = false; }
    }
    const summaryText = computed(() => {
      if (!rows.value.length) return "";
      const c = {};
      rows.value.forEach(r => { c[r.status] = (c[r.status] || 0) + 1; });
      return Object.keys(c).map(k => (statusCn[k] || k) + " " + c[k] + " 件").join(" · ");
    });
    const track = ref(null);
    const flowNodes = ["收货", "暂存", "落格", "集包", "入区", "发运"];
    const zoneNodes = [
      { route: "DB", label: "东北", x: 600, y: 36 },
      { route: "XB", label: "西北", x: 320, y: 66 },
      { route: "HB", label: "华北", x: 500, y: 78 },
      { route: "HD", label: "华东", x: 600, y: 136 },
      { route: "HZ", label: "华中", x: 460, y: 158 },
      { route: "XN", label: "西南", x: 296, y: 188 },
      { route: "HN", label: "华南", x: 520, y: 228 }
    ];
    const destRoute = computed(() => (track.value && track.value.destination)
      ? track.value.destination.route_no : "");
    const destNode = computed(() => zoneNodes.find(z => z.route === destRoute.value) || null);
    function closeTrack() { track.value = null; }
    async function openTrack(r) {
      try {
        track.value = await api("/api/scans/" + r.scan_id + "/track");
        detail.value = await api("/api/scans/" + r.scan_id);
        zoneInfo.value = null;
      } catch (e) { alert("查轨迹失败：" + e.message); }
    }
    const zoneInfo = ref(null);
    const selectedZone = ref("");
    async function loadZone(route) {
      selectedZone.value = route;
      try { zoneInfo.value = await api("/api/zone-info?route=" + encodeURIComponent(route)); }
      catch (e) { zoneInfo.value = null; }
    }
    function openPreview() { if (preview.value) window.open(preview.value, "_blank"); }
    function viewImage(r) {
      if (r.image_path) preview.value = "/api/image?path=" + encodeURIComponent(r.image_path);
    }
    function statusStyle(st) {
      if (st === "stored") return { bg: "#ecfdf5", fg: "#047857" };
      if (st === "pending_review") return { bg: "#fffbeb", fg: "#b45309" };
      if (st === "rejected") return { bg: "#fef2f2", fg: "#b91c1c" };
      if (st === "shipped") return { bg: "#eff6ff", fg: "#1d4ed8" };
      return { bg: "#f1f5f9", fg: "#475569" };
    }

    async function search(text) {
      const q = (text || kw.value).trim();
      err.value = ""; searched.value = false;
      if (!q) { rows.value = []; err.value = "请输入运单号、手机尾号或袋号"; return; }
      searched.value = true;
      kw.value = q;
      try {
        rows.value = await api("/api/scans?kw=" + encodeURIComponent(q) + "&limit=30");
        remember(q);
        if (rows.value.length) openTrack(rows.value[0]); else track.value = null;
      } catch (e) { err.value = "查询失败：" + e.message; rows.value = []; }
    }
    function quick(v) { kw.value = v; search(v); }
    function saveHistory() {
      try { localStorage.setItem(KEY, JSON.stringify(history.value)); } catch (e) {}
    }
    function removeHistory(i) { history.value.splice(i, 1); saveHistory(); }
    function clearHistory() { history.value = []; saveHistory(); }
    const statusLegend = [
      { key: "pending_review", name: "待复核", bg: "#fffbeb", fg: "#b45309", desc: "识别有疑点，等人工核对" },
      { key: "stored", name: "暂存", bg: "#ecfdf5", fg: "#047857", desc: "已上架到收货货位" },
      { key: "sorted", name: "已落格", bg: "#eff6ff", fg: "#1d4ed8", desc: "已分到分拣格口" },
      { key: "staged", name: "已入区", bg: "#ecfeff", fg: "#0e7490", desc: "包已放到入区暂存位" },
      { key: "rejected", name: "已驳回", bg: "#fef2f2", fg: "#b91c1c", desc: "人工判定不收，可重扫" }
    ];
    async function searchStatus(status) {
      err.value = ""; searched.value = true;
      try { rows.value = await api("/api/scans?status=" + status + "&limit=30"); }
      catch (e) { err.value = "查询失败：" + e.message; rows.value = []; }
    }

    onMounted(() => {
      const m = (location.hash || "").match(/[?&]kw=([^&]+)/);
      if (m) { kw.value = decodeURIComponent(m[1]); search(); }
      // 字段待补全时最多轮询 2 分钟（在线补全场景）；离线补全不在这里无限轮询
      let enrichPolls = 0;
      setInterval(async () => {
        if (detail.value && detail.value.enrich_status === "pending" && detail.value.scan_id && enrichPolls < 40) {
          enrichPolls += 1;
          try { detail.value = await api("/api/scans/" + detail.value.scan_id); } catch (e) {}
        }
      }, 3000);
    });
    return { kw, rows, err, searched, history, examples, statusCn, statusStyle, search, quick,
             viewImage, preview, openPreview, removeHistory, clearHistory, statusLegend, searchStatus,
             track, flowNodes, openTrack, closeTrack, zoneNodes, destRoute, destNode,
             detail, openDetail, enriching, enrichDetail, summaryText, zoneInfo, loadZone, selectedZone };
  }
};

/* ---------------- 现场监控 ---------------- */
const MonitorView = {
  template: `
  <div>
    <h1>现场监控</h1>
    <div class="sub">识别区 / 入区区，截图可留证</div>
    <div class="row">
      <span class="filter" :class="{on: area === '识别区'}" @click="switchArea('识别区')"><span class="ico" v-html="ICONS.search"></span>识别区</span>
      <span class="filter" :class="{on: area === '入区区'}" @click="switchArea('入区区')"><span class="ico" v-html="ICONS.package"></span>入区区</span>
      <span class="sub" style="margin-left:auto;margin:0">{{ picked ? (area + ' · 已选 ' + picked) : (area + ' · 未选具体对象（可选）') }}</span>
    </div>

    <div style="display:flex;gap:16px;align-items:flex-start">
      <div class="panel" style="flex:1;min-width:0">
        <div style="position:relative;background:#0f172a;border-radius:14px;overflow:hidden;aspect-ratio:4/3">
          <video ref="video" playsinline muted style="width:100%;height:100%;object-fit:contain"></video>
          <span v-if="live" style="position:absolute;left:12px;top:12px;background:rgba(239,68,68,.9);color:#fff;font-size:12px;padding:2px 10px;border-radius:999px">● LIVE</span>
          <div v-if="!live" style="position:absolute;inset:0;display:grid;place-items:center;color:#94a3b8;font-size:13px;text-align:center;padding:20px">
            点「打开摄像头」开始<br>第一次会请求权限
          </div>
        </div>
        <div class="row" style="margin-top:12px">
          <button class="btn primary" @click="openCam">打开摄像头</button>
          <button class="btn" :disabled="!live" @click="stopCam">停止</button>
          <select v-model="device" @change="switchDevice" style="padding:8px 12px;border:1px solid var(--line);border-radius:12px">
            <option value="">默认摄像头</option>
            <option v-for="d in devices" :key="d.deviceId" :value="d.deviceId">{{ d.label || '摄像头' }}</option>
          </select>
          <button class="btn" :disabled="!live" @click="shot"><span class="ico" v-html="ICONS.camera"></span>截图留证</button>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
          <a v-for="u in shots" :key="u" :href="u" target="_blank"><img :src="u" style="width:76px;height:58px;object-fit:cover;border-radius:8px;border:1px solid var(--line)"></a>
        </div>
      </div>

      <div class="panel" style="width:360px;flex:0 0 360px;max-height:620px;overflow:auto">
        <b>{{ area === '识别区' ? '最近识别的件' : '刚入区的包' }}</b>
        <div style="margin-top:10px">
          <div v-for="it in items" :key="it.no" class="list-item" :class="{active: picked === it.no}" @click="pick(it.no)">
            <div style="font-weight:700">{{ it.no }}<span class="tag" v-if="it.tag" style="margin-left:6px">{{ it.tag }}</span></div>
            <div style="font-size:12px;color:#8b93a7">{{ it.meta }}</div>
          </div>
          <div v-if="!items.length" style="color:#8b93a7;text-align:center;padding:18px">暂无记录</div>
        </div>
      </div>
    </div>
  </div>`,
  setup() {
    const area = ref("识别区");
    const video = ref(null);
    const devices = ref([]);
    const device = ref("");
    const live = ref(false);
    const items = ref([]);
    const picked = ref("");
    const shots = ref([]);
    let stream = null;

    async function listDevices() {
      try {
        const all = await navigator.mediaDevices.enumerateDevices();
        devices.value = all.filter(d => d.kind === "videoinput");
      } catch (e) {}
    }

    async function openCam() {
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          video: device.value ? { deviceId: { exact: device.value } } : { width: 1280, height: 720 },
          audio: false
        });
        video.value.srcObject = stream;
        await video.value.play();
        live.value = true;
        await listDevices();
      } catch (e) { alert("打不开摄像头：" + e.message); }
    }
    function stopCam() {
      if (stream) { stream.getTracks().forEach(t => t.stop()); stream = null; }
      if (video.value) video.value.srcObject = null;
      live.value = false;
    }
    function switchDevice() { if (live.value) { stopCam(); openCam(); } }

    async function loadList() {
      if (area.value === "识别区") {
        const rows = await api("/api/monitor/recent-scans?limit=20");
        items.value = rows.map(r => ({
          no: r.biz_no, tag: r.status === "stored" ? "自动放行" : "待复核",
          meta: "段码 " + (r.segment || "-") + " · " + (r.carrier || "未判定") + " · " + (r.created_at || "").slice(5, 16)
        }));
        autoPick();
      } else {
        const rows = await api("/api/monitor/staged?limit=20");
        items.value = rows.map(b => ({
          no: b.bag_no, tag: "",
          meta: (b.zone || "-") + " 区 · " + (b.slot || "-") + " · " + (b.parcel_count || 0) + " 件 · " + (b.staged_at || "").slice(5, 16)
        }));
        autoPick();
      }
    }
    async function switchArea(a) { area.value = a; picked.value = ""; await loadList(); }
    function autoPick() {
      if (!items.value.length) { picked.value = ""; return; }
      if (!items.value.some(x => x.no === picked.value)) picked.value = items.value[0].no;
    }
    function pick(no) { picked.value = no; }

    async function shot() {
      if (!stream) { alert("先打开摄像头"); return; }
      const canvas = document.createElement("canvas");
      canvas.width = video.value.videoWidth || 1280;
      canvas.height = video.value.videoHeight || 720;
      canvas.getContext("2d").drawImage(video.value, 0, 0, canvas.width, canvas.height);
      const r = await api("/api/monitor/snapshot", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ image: canvas.toDataURL("image/jpeg", 0.85), bag_no: picked.value, area: area.value })
      });
      shots.value.unshift(r.url);
      shots.value = shots.value.slice(0, 6);
    }

    onMounted(async () => { await listDevices(); await loadList(); setInterval(loadList, 15000); });
    return { area, video, devices, device, live, items, picked, shots, autoPick,
             openCam, stopCam, switchDevice, switchArea, pick, shot };
  }
};

/* ---------------- 智能助手 ---------------- */
const AssistantView = {
  template: `
  <div>
    <h1>智能助手</h1>
    <div class="sub">库存 · 班次 · 查件 · 积压 · 异常 · 规程</div>

    <div class="row" style="margin-bottom:10px">
      <button class="btn primary" @click="newChat">＋ 新建对话</button>
      <select :value="currentId" @change="pickChat($event.target.value)"
              style="min-width:220px;padding:8px 12px;border:1px solid var(--line);border-radius:12px">
        <option v-for="s in sessions" :key="s.id" :value="s.id">{{ s.title }}（{{ s.messages.length }}）</option>
      </select>
      <button class="btn" @click="deleteChat">删除对话</button>
      <button class="btn" @click="openSettings">助手设置</button>
      <span class="sub" style="margin:0">{{ sessions.length }} 个对话 · 上下文约 {{ contextChars }} 字</span>
    </div>

    <div class="panel" style="min-height:520px;display:flex;flex-direction:column">
      <div style="flex:1;overflow:auto;max-height:520px" ref="scrollBox">
        <div v-if="!messages.length" style="color:#8b93a7;padding:10px">
          <div style="margin-bottom:10px">你好，可以问我库存、班次、包裹去向、异常情况。常见问题走规则，毫秒级；复杂问题交给模型。</div>
          <div class="row" style="flex-wrap:wrap">
            <span class="filter" v-for="q in suggestions" :key="q" @click="send(q)">{{ q }}</span>
          </div>
        </div>
        <div v-for="(m, i) in messages" :key="i" style="display:flex;gap:10px;margin-bottom:14px"
             :style="{flexDirection: m.role === 'user' ? 'row-reverse' : 'row'}">
          <div :style="{width:'32px',height:'32px',borderRadius:'10px',display:'grid',placeItems:'center',flex:'0 0 32px',background: m.role==='user' ? '#1d4ed8' : '#ecfeff', color: m.role==='user' ? '#fff' : '#111'}">
            {{ m.role === 'user' ? '我' : 'AI' }}
          </div>
          <div style="max-width:76%">
            <div :style="{background: m.role==='user' ? 'linear-gradient(135deg,#0ea5e9,#1d4ed8)' : '#fff',
                          color: m.role==='user' ? '#fff' : '#111827', border:'1px solid ' + (m.role==='user' ? 'transparent' : '#eceff7'),
                          borderRadius:'14px', padding:'10px 14px', whiteSpace:'pre-wrap', lineHeight:'1.75'}">{{ m.text }}</div>
            <div v-if="m.sources && m.sources.length" class="cites">
              依据：<span v-for="s in m.sources" :key="s" class="cite">{{ s }}</span>
            </div>
            <div v-if="m.meta" style="font-size:11.5px;color:#8b93a7;margin-top:4px">{{ m.meta }}</div>
          </div>
        </div>
        <div v-if="typing" style="color:#8b93a7;font-size:13px;padding-left:44px">正在查询…</div>
      </div>

      <div class="row" style="margin-top:12px">
        <button class="btn" @click="pickImage" title="发一张图"><span class="ico" v-html="ICONS.image"></span></button>
        <button class="btn" @click="pickFolder" title="上传整个文件夹批量识别">📁</button>
        <button class="btn" @click="pickDoc" title="上传资料到知识库">📚</button>
        <button class="btn" @click="voice" title="语音输入"><span class="ico" v-html="ICONS.mic"></span></button>
        <input ref="fileInput" type="file" accept="image/*" style="display:none" @change="uploadImage">
        <input ref="folderInput" type="file" webkitdirectory directory multiple style="display:none" @change="uploadFolder">
        <input ref="docInput" type="file" accept=".txt,.md,.docx,.pdf" style="display:none" @change="uploadDoc">
        <input v-model="input" @keyup.enter="send()" placeholder="例如：尾号 0580 的件在哪"
               style="flex:1;padding:10px 14px;border:1px solid var(--line);border-radius:12px">
        <button class="btn primary" :disabled="busy" @click="send()">发送</button>
        <button class="btn" @click="clear">清空</button>
      </div>
    </div>

    <div v-if="showSettings" class="modal-mask" @click.self="showSettings = false">
      <div class="modal-box" style="max-width:560px">
        <div class="row"><b>助手设置</b><span class="sub" style="margin-left:auto;margin:0">改完对新对话生效</span></div>
        <div class="detail-grid" style="margin-top:12px">
          <div class="dcell" style="grid-column:span 2"><span>模型名称</span><input v-model="settings.model" placeholder="如 Qwen/Qwen2.5-72B-Instruct" class="sinput"></div>
          <div class="dcell"><span>温度（0~1.5）</span><input v-model.number="settings.temperature" type="number" step="0.1" class="sinput"></div>
          <div class="dcell"><span>上下文上限（字）</span><input v-model.number="settings.context_limit" type="number" step="1000" class="sinput"></div>
        </div>
        <div class="kv" style="margin-top:10px">
          当前会话：{{ messages.length }} 条消息 · 约 {{ contextChars }} 字（上限 {{ settings.context_limit }} 字）
        </div>
        <div class="row" style="margin-top:14px;justify-content:flex-end">
          <button class="btn primary" @click="saveSettings">保存</button>
          <button class="btn" @click="showSettings = false">取消</button>
        </div>
      </div>
    </div>
  </div>`,
  setup() {
    const SKEY = "whs_chat_sessions";
    const OLDKEY = "whs_vue_chat";
    const sessions = ref([]);
    const currentId = ref("");
    const showSettings = ref(false);
    const settings = ref({ model: "", temperature: 0.3, context_limit: 8000 });
    const contextChars = computed(() => messages.value.reduce((n, m) => n + String(m.text || "").length, 0));
    async function openSettings() {
      try { settings.value = await api("/api/assistant/settings"); } catch (e) {}
      showSettings.value = true;
    }
    async function saveSettings() {
      try {
        settings.value = await api("/api/assistant/settings", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify(settings.value) });
        showSettings.value = false;
        alert("设置已保存");
      } catch (e) { alert("保存失败：" + e.message); }
    }
    const messages = ref([]);
    const input = ref("");
    const busy = ref(false);
    const typing = ref(false);
    const scrollBox = ref(null);
    const fileInput = ref(null);
    const suggestions = ["库存有多少包", "午班要发几个袋", "尾号0580的件在哪", "今天有哪些异常件",
                         "11月28日川A12345拉了几袋", "破损件怎么处理"];

    function persist() {
      const cur = sessions.value.find(s => s.id === currentId.value);
      if (cur) cur.messages = messages.value.slice(-50);
      try { localStorage.setItem(SKEY, JSON.stringify({ current: currentId.value, items: sessions.value })); } catch (e) {}
    }
    function newChat() {
      persist();
      const id = Date.now().toString(36);
      sessions.value.unshift({ id, title: "新对话", messages: [] });
      currentId.value = id;
      messages.value = [];
      persist();
    }
    function pickChat(id) {
      persist();                 // 先存旧对话
      currentId.value = id;
      const s = sessions.value.find(x => x.id === id);
      messages.value = s ? s.messages.slice() : [];
      persist();
    }
    async function deleteChat() {
      if (sessions.value.length <= 1) { alert("至少保留一个对话"); return; }
      if (!(await uiConfirm("删除当前对话？", "删除对话"))) return;
      sessions.value = sessions.value.filter(x => x.id !== currentId.value);
      currentId.value = sessions.value[0].id;
      messages.value = sessions.value[0].messages.slice();
      persist();
    }
    (function loadSessions() {
      try {
        const d = JSON.parse(localStorage.getItem(SKEY) || "null");
        if (d && Array.isArray(d.items) && d.items.length) {
          sessions.value = d.items;
          currentId.value = d.current || d.items[0].id;
        }
      } catch (e) {}
      if (!sessions.value.length) {
        let old = [];
        try { old = JSON.parse(localStorage.getItem(OLDKEY) || "[]"); } catch (e) {}
        const id = Date.now().toString(36);
        sessions.value = [{ id, title: old.length ? "历史对话" : "新对话", messages: Array.isArray(old) ? old : [] }];
        currentId.value = id;
      }
      const cur = sessions.value.find(x => x.id === currentId.value) || sessions.value[0];
      currentId.value = cur.id;
      messages.value = cur.messages.slice();
    })();
    function save() {
      const firstUser = messages.value.find(m => m.role === "user");
      const cur = sessions.value.find(s => s.id === currentId.value);
      if (cur && firstUser) cur.title = String(firstUser.text).slice(0, 18);
      persist();
    }
    function scroll() { const el = scrollBox.value; if (el) el.scrollTop = el.scrollHeight; }

    async function send(text) {
      const q = (text || input.value).trim();
      if (!q || busy.value) return;
      input.value = "";
      busy.value = true;
      messages.value.push({ role: "user", text: q });
      typing.value = true;
      save(); scroll();

      const idx = messages.value.length;
      messages.value.push({ role: "bot", text: "", meta: "" });

      try {
        const history = messages.value.slice(-7, -1).map(m => ({
          role: m.role === "user" ? "user" : "assistant",
          text: String(m.text || "").slice(0, 300)
        }));
        const res = await fetch("/api/chat/stream", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message: q, history })
        });
        if (res.status === 401) { location.href = "/login"; return; }
        const reader = res.body.getReader();
        const dec = new TextDecoder();
        let buf = "", acc = "", meta = null;

        while (true) {
          const part = await reader.read();
          if (part.done) break;
          buf += dec.decode(part.value, { stream: true });
          let p;
          while ((p = buf.indexOf("\n\n")) >= 0) {
            const raw = buf.slice(0, p); buf = buf.slice(p + 2);
            if (raw.indexOf("data:") !== 0) continue;
            let ev; try { ev = JSON.parse(raw.slice(5).trim()); } catch (e) { continue; }
            if (ev.type === "meta") { meta = ev; }
            else if (ev.type === "tool") { if (meta) meta.tool = ev.name; }
            else if (ev.type === "delta") {
              acc += ev.text;
              messages.value[idx].text = acc;
              typing.value = false;
              scroll();
            } else if (ev.type === "done") {
              const toolCn = { zone_summary: "库存汇总", shift_plan: "班次计划", backlog: "积压查询",
                               daily_stats: "今日日报", daily_exceptions: "异常核验",
                               vehicle_manifest: "按车查询", inventory_today: "进出存",
                               recognize_scan: "重新识别",
                               document_summary: "库单统计",
                               sql_query: "数据库查询", query_logs: "日志查询",
                               pipeline_status: "环节积压", system_overview: "系统概览",
                               rerecognize_pending: "批量重识别", recognition_issues: "识别问题统计",
                               apply_recognition: "识别结果写回" };
              const label = meta && meta.via === "rule" ? "规则命中" : (meta && meta.via === "llm" ? "模型回答" : "知识库");
              messages.value[idx].meta = label + (meta && meta.tool ? " · " + (toolCn[meta.tool] || meta.tool) : "") +
                                          (ev.latency_ms ? " · " + ev.latency_ms + " 毫秒" : "");
              messages.value[idx].sources = (meta && meta.sources) || [];
            }
          }
        }
        if (!messages.value[idx].text) messages.value[idx].text = "没查到。";
      } catch (e) {
        messages.value[idx].text = "出错了：" + e.message;
      } finally {
        typing.value = false;
        busy.value = false;
        save();
        scroll();
      }
    }

    async function clear() { if (await uiConfirm("清空对话记录？", "清空对话")) { messages.value = []; save(); } }
    function pickImage() { fileInput.value && fileInput.value.click(); }
    function pickFolder() { folderInput.value && folderInput.value.click(); }
    const docInput = ref(null);
    function pickDoc() { docInput.value && docInput.value.click(); }
    async function uploadDoc(ev) {
      const f = ev.target.files && ev.target.files[0];
      ev.target.value = "";
      if (!f) return;
      typing.value = true; scroll();
      try {
        const b64 = await new Promise((res, rej) => {
          const fr = new FileReader();
          fr.onload = () => res(String(fr.result).split(",")[1] || "");
          fr.onerror = rej;
          fr.readAsDataURL(f);
        });
        const r = await api("/api/kb/upload", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ filename: f.name, content: b64 })
        });
        messages.value.push({ role: "bot",
          text: "已把《" + r.title + "》加入资料库，共 " + r.chunks + " 段。以后可以直接问我这份资料里的内容。",
          meta: "资料入库" });
        save();
      } catch (e) {
        messages.value.push({ role: "bot", text: "资料入库失败：" + e.message, meta: "资料入库" });
      } finally { typing.value = false; scroll(); }
    }
    const folderInput = ref(null);
    async function uploadFolder(ev) {
      const files = Array.from(ev.target.files || []).filter(f => /\.(jpg|jpeg|png|webp)$/i.test(f.name)).slice(0, 20);
      ev.target.value = "";
      if (!files.length) { alert("文件夹里没有图片"); return; }
      messages.value.push({ role: "user", text: "📁 批量识别：" + files.length + " 张图" });
      typing.value = true; scroll();
      let stored = 0, pending = 0, failed = 0;
      for (const file of files) {
        try {
          const dataUrl = await new Promise((res, rej) => {
            const fr = new FileReader(); fr.onload = () => res(fr.result); fr.onerror = rej; fr.readAsDataURL(file);
          });
          const r = await api("/api/recognize/photo", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ image: dataUrl, create: true })
          });
          if (r.saved && r.saved.status === "stored") stored += 1; else pending += 1;
        } catch (e) { failed += 1; }
      }
      typing.value = false;
      messages.value.push({ role: "bot",
        text: "批量识别完成：自动放行 " + stored + " 张，待复核 " + pending + " 张" + (failed ? ("，失败 " + failed + " 张") : "") + "。",
        meta: "文件夹批量" });
      save(); scroll();
    }

    async function uploadImage(ev) {
      const file = ev.target.files && ev.target.files[0];
      ev.target.value = "";
      if (!file) return;
      const dataUrl = await new Promise((res, rej) => {
        const fr = new FileReader(); fr.onload = () => res(fr.result); fr.onerror = rej; fr.readAsDataURL(file);
      });
      messages.value.push({ role: "user", text: "📷 图片识别：" + file.name });
      typing.value = true; scroll();
      try {
        const r = await api("/api/chat/document", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ image: dataUrl, question: input.value.trim() })
        });
        messages.value.push({ role: "bot", text: r.answer || "没读出内容", meta: "图片识别 · 读出 " + (r.ocr_chars || 0) + " 字" });
      } catch (e) {
        messages.value.push({ role: "bot", text: "图片识别失败：" + e.message });
      } finally { typing.value = false; save(); scroll(); }
    }

    function voice() {
      const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SR) { alert("这个浏览器不支持语音输入，试试 Edge 或 Chrome"); return; }
      const rec = new SR();
      rec.lang = "zh-CN";
      rec.onresult = (ev) => { input.value = ev.results[0][0].transcript; send(); };
      rec.onerror = () => alert("没听清，再试一次");
      rec.start();
    }

    return { messages, input, busy, typing, scrollBox, fileInput, suggestions,
             sessions, currentId, send, clear, pickImage, uploadImage, voice, folderInput, pickFolder, uploadFolder, pickChat,
             showSettings, settings, contextChars, openSettings, saveSettings,
             docInput, pickDoc, uploadDoc,
             newChat, pickChat, deleteChat };
  }
};

/* ---------------- 分拣台 ---------------- */

const SortView = {
  components: { OperationStandard },
  template: `
  <div>
    <h1>分拣集包台</h1>
    <div class="sub">落格 · 集包 · 打牌 · 入区 · 发运 <OperationStandard kind="sort" /></div>

    <div class="row">
      <span class="filter" :class="{on: tab === 'sort'}" @click="tab = 'sort'">① 分拣</span>
      <span class="filter" :class="{on: tab === 'bag'}" @click="tab = 'bag'">② 集包</span>
      <span class="filter" :class="{on: tab === 'ship'}" @click="tab = 'ship'">③ 发运</span>
      <span class="sub" style="margin-left:auto;margin:0">待落格 {{ waits.length }} · 待集包 {{ sortedCount }} · 待发 {{ closed.length }}</span>
      <button class="btn" @click="loadAll">刷新</button>
    </div>

    <div class="panel" style="margin-bottom:12px">
      <div class="row"><b>在岗人员</b><span class="sub" style="margin:0">主管看谁在岗、最近落在哪个格口</span></div>
      <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:10px">
        <div v-for="w in workers" :key="w.name" class="wcard">
          <div class="row" style="gap:6px">
            <b>{{ cnUser(w.name) }}</b>
            <span class="tag" :style="w.online ? 'background:#ecfdf5;color:#047857' : 'background:#f1f5f9;color:#94a3b8'">{{ w.online ? '在线' : '离线' }}</span>
          </div>
          <div class="kv"><b style="color:#0f172a">{{ w.station || '未排班' }}</b></div>
          <a class="btn" style="margin-top:6px;padding:3px 10px;font-size:12px;text-decoration:none"
             :href="'#/messages?to=' + encodeURIComponent(w.name)">发消息</a>
        </div>
        <div v-if="!workers.length" style="color:#8b93a7;font-size:13px">还没有人员数据</div>
      </div>
    </div>

    <div v-if="tab === 'sort'" class="panel">
      <b>待落格</b>
      <div class="grid" style="margin-top:12px">
        <div class="tcard" v-for="s in waits" :key="s.scan_id" @click="openScan(s.scan_id)" style="cursor:pointer">
          <div style="display:flex;gap:10px">
            <img v-if="s.image_path" :src="'/api/image?path=' + encodeURIComponent(s.image_path)"
                 style="width:62px;height:62px;object-fit:cover;border-radius:8px;border:1px solid var(--line)">
            <div style="min-width:0">
              <b>{{ s.biz_no }}</b>
              <div class="kv" style="margin-top:4px">{{ s.receiver || '未知收件人' }} · {{ s.carrier || '未判定' }}</div>
              <div class="kv">段码 {{ s.segment || '-' }} · {{ (s.created_at||'').slice(5,16) }}</div>
            </div>
          </div>
          <button class="btn primary" style="margin-top:8px" @click.stop="doSort(s.scan_id)">落格</button>
        </div>
        <div v-if="!waits.length" class="tcard" style="text-align:center;color:#8b93a7">没有待落格的件</div>
      </div>
    </div>

    <div v-if="tab === 'bag'" class="panel">
      <b>按大区集包</b>
      <div class="row" style="margin-top:12px">
        <select v-model="bagRoute" style="padding:8px 12px;border:1px solid var(--line);border-radius:12px">
          <option value="">选择路线</option>
          <option v-for="r in routeGroups" :key="r.route" :value="r.route">{{ r.route }}（{{ r.scans.length }} 件）</option>
        </select>
        <button class="btn primary" :disabled="!bagRoute" @click="doBag">加入新袋</button>
        <span class="sub" style="margin:0">把这条路线已落格的件装进一个新袋</span>
      </div>

      <div v-if="bagRoute" style="margin-top:12px">
        <div v-for="r in routeGroups" :key="r.route">
          <template v-if="r.route === bagRoute">
            <div style="font-size:12px;color:#8b93a7;margin-bottom:6px">将装入：{{ r.scans.map(x => x.biz_no).join('、') }}</div>
          </template>
        </div>
      </div>

      <b style="display:block;margin-top:18px">正在集包</b>
      <table style="margin-top:8px">
        <thead><tr><th>袋号</th><th>大区</th><th>件数</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="b in open" :key="b.bag_no">
            <td><b>{{ b.bag_no }}</b></td><td>{{ b.zone }}</td><td>{{ b.parcel_count }}</td>
            <td><button class="btn primary" @click="doClose(b.bag_no)">封包</button></td>
          </tr>
          <tr v-if="!open.length"><td colspan="4" style="text-align:center;color:#8b93a7">没有打开的包</td></tr>
        </tbody>
      </table>

      <b style="display:block;margin-top:18px">已封包，待入区</b>
      <div class="grid" style="margin-top:8px">
        <div class="tcard" v-for="b in closed" :key="b.bag_no">
          <div style="font-weight:800">{{ b.bag_no }}</div>
          <div class="kv">{{ b.zone }} 区 · {{ b.parcel_count }} 件</div>
          <div class="row" style="margin:8px 0 0">
            <input v-model="slots[b.bag_no]" :placeholder="'B-' + b.route_no + '-R1-03'" style="flex:1;padding:8px;border:1px solid var(--line);border-radius:10px">
            <button class="btn primary" @click="doStage(b.bag_no)">入区</button>
          </div>
          <button class="btn" style="margin-top:8px" @click="showLabel(b.bag_no)">看袋牌</button>
          <div v-if="labels[b.bag_no]" style="margin-top:8px">
            <img :src="labels[b.bag_no]" style="width:100%;border:1px solid var(--line);border-radius:8px">
          </div>
        </div>
        <div v-if="!closed.length" class="tcard" style="text-align:center;color:#8b93a7">没有待入区的包</div>
      </div>
      <div style="margin-top:18px">
        <b>件状态跟踪</b>
        <table style="margin-top:8px">
          <thead><tr><th>运单号</th><th>状态</th><th>环节</th><th>袋号</th><th>时间</th></tr></thead>
          <tbody>
            <tr v-for="s in trackRows" :key="s.scan_id">
              <td><b>{{ s.biz_no }}</b></td>
              <td>{{ statusCn[s.status] || s.status }}</td>
              <td>{{ stageCn[s.stage] || s.stage || '-' }}</td>
              <td>{{ s.bag_no || '-' }}</td>
              <td>{{ (s.created_at||'').slice(5,16) }}</td>
            </tr>
            <tr v-if="!trackRows.length"><td colspan="5" style="text-align:center;color:#8b93a7">暂无记录</td></tr>
          </tbody>
        </table>
      </div>
    </div>

    <div v-if="previewImg" class="modal-mask" style="z-index:3000" @click.self="previewImg = ''">
      <div class="modal-box" style="max-width:960px">
        <img :src="previewImg" style="width:100%;max-height:76vh;object-fit:contain;border-radius:12px;background:#0f172a">
        <div class="row" style="margin-top:10px;justify-content:flex-end">
          <button class="btn" @click="previewImg = ''">关闭</button>
        </div>
      </div>
    </div>

    <div v-if="detail" class="modal-mask" @click.self="detail = null">
      <div class="modal-box" style="max-width:1100px">
        <div class="row"><b>{{ detail.biz_no }}</b>
          <span class="tag">{{ statusCn[detail.status] || detail.status }}</span>
          <span class="sub" style="margin-left:auto;margin:0">{{ detail.carrier || '未判定' }}</span></div>
        <div style="display:flex;gap:14px;margin-top:12px;align-items:flex-start">
          <img v-if="detail.image_path" :src="'/api/image?path=' + encodeURIComponent(detail.image_path)"
               @click="showPhoto('/api/image?path=' + encodeURIComponent(detail.image_path))"
               style="flex:0 0 460px;width:460px;height:350px;object-fit:contain;background:#0f172a;border-radius:10px;cursor:zoom-in">
          <div v-else style="flex:0 0 460px;width:460px;height:350px;display:flex;flex-direction:column;gap:6px;align-items:center;justify-content:center;background:#f1f5f9;border:1px dashed #cbd5e1;border-radius:10px;color:#94a3b8;font-size:13px">
            <span>无面单照片</span><span style="font-size:11px">这件是手工录入的测试数据</span>
          </div>
          <div style="flex:1">
            <div class="detail-grid">
              <div class="dcell"><span>收件人</span><b>{{ detail.receiver || '-' }}</b></div>
              <div class="dcell"><span>电话</span><b>{{ detail.phone || '-' }}</b></div>
              <div class="dcell"><span>段码</span><b>{{ detail.segment || '-' }}</b></div>
              <div class="dcell"><span>重量</span><b>{{ detail.weight_kg == null ? '-' : detail.weight_kg + ' kg' }}</b></div>
              <div class="dcell"><span>状态</span><b>{{ statusCn[detail.status] || detail.status }}</b></div>
              <div class="dcell"><span>暂存位</span><b>{{ detail.shelf || '-' }}</b></div>
            </div>
            <div v-if="detail.address" class="kv" style="margin-top:8px">地址：{{ detail.address }}</div>
            <div class="kv" style="margin-top:8px">入库时间：{{ (detail.created_at || '').replace('T',' ') }}</div>
          </div>
        </div>
        <div class="row" style="margin-top:12px;justify-content:flex-end">
          <button class="btn primary" v-if="detail.status === 'stored'" @click="doSort(detail.scan_id); detail = null">落格</button>
          <button class="btn" @click="detail = null">关闭</button>
        </div>
      </div>
    </div>

    <div v-if="tab === 'ship'" class="panel">
      <div class="row">
        <b>班次发运计划</b>
        <select v-model="shift" @change="loadPlan" style="padding:8px 12px;border:1px solid var(--line);border-radius:12px">
          <option v-for="s in shifts" :key="s.shift_no" :value="s.shift_no">{{ s.name }}（{{ s.depart_time }}）</option>
        </select>
      </div>
      <div v-if="plan" class="cards">
        <div class="card"><div class="k">待发包数</div><div class="v">{{ plan.total_bags }}</div></div>
        <div class="card"><div class="k">件数</div><div class="v">{{ plan.total_parcels }}</div></div>
        <div class="card"><div class="k">需要车辆</div><div class="v">{{ plan.total_vehicles }}</div></div>
      </div>
      <table v-if="plan">
        <thead><tr><th>路线</th><th>包数</th><th>件数</th><th>车辆</th></tr></thead>
        <tbody>
          <tr v-for="r in plan.routes" :key="r.route_no"><td>{{ r.route_no }}</td><td>{{ r.bags }}</td><td>{{ r.parcels }}</td><td>{{ r.vehicles }}</td></tr>
          <tr v-if="!plan.routes.length"><td colspan="4" style="text-align:center;color:#8b93a7">本班次暂无待发包</td></tr>
        </tbody>
      </table>
      <div class="row" style="margin-top:14px">
        <input v-model="dispatchNo" placeholder="发运单号，如 S3-20261130" style="flex:1;padding:9px 12px;border:1px solid var(--line);border-radius:12px">
        <input v-model="plate" placeholder="车牌（可空）" style="width:180px;padding:9px 12px;border:1px solid var(--line);border-radius:12px">
        <button class="btn primary" :disabled="!plan || !plan.total_bags" @click="doDispatch">整班发运</button>
      </div>
    </div>
  </div>
  <div v-if="labelModal" class="modal-mask" @click.self="labelModal = ''">
    <div class="modal-box">
      <div style="font-weight:700;margin-bottom:8px">集包袋牌</div>
      <img :src="labelModal" style="width:100%;border:1px solid var(--line);border-radius:10px">
      <div class="row" style="margin-top:10px;justify-content:flex-end">
        <button class="btn" @click="printLabel">打印</button>
        <button class="btn" @click="labelModal = ''">关闭</button>
      </div>
    </div>
  </div>`,
  setup() {
    const tab = ref((function () {
      const m = (location.hash || "").match(/[?&]tab=(sort|bag|ship)/);
      return m ? m[1] : "sort";
    })());
    watch(tab, (t) => {
      const base = "#/sort";
      if (location.hash.indexOf(base) === 0) history.replaceState(null, "", base + "?tab=" + t);
    });
    const scans = ref([]);
    const chutes = ref([]);
    const open = ref([]);
    const closed = ref([]);
    const shifts = ref([]);
    const shift = ref("");
    const plan = ref(null);
    const dispatchNo = ref("");
    const plate = ref("");
    const bagRoute = ref("");
    const detail = ref(null);
    const previewImg = ref("");
    const workers = ref([]);
    function showPhoto(url) {
      detail.value = null;
      previewImg.value = url;
    }
    async function loadWorkers() {
      try { workers.value = (await api("/api/sort/workers")).items || []; } catch (e) { workers.value = []; }
    }
    async function openScan(id) {
      try { detail.value = await api("/api/scans/" + id); } catch (e) { alert("读详情失败：" + e.message); }
    }
    const slots = reactive({});
    const labels = reactive({});
    const labelModal = ref("");
    const statusCn = { pending_review: "待复核", stored: "暂存", sorted: "已落格", bagged: "已集包", staged: "已入区", shipped: "已发运", rejected: "已驳回" };
    const stageCn = { sorted: "已落格", bagged: "已集包", staged: "已入区", shipped: "已发运" };
    const trackRows = computed(() => scans.value.slice(0, 10));

    const waits = computed(() => scans.value.filter(s => ["pending_review", "stored"].indexOf(s.status) >= 0 && (!s.stage || s.stage === "ready_sort")));
    const sorted = computed(() => scans.value.filter(s => s.status === "sorted"));
    const chuteMap = computed(() => {
      const m = {};
      chutes.value.forEach(c => { m[c.code] = c; });
      return m;
    });
    const routeGroups = computed(() => {
      const g = {};
      sorted.value.forEach(s => {
        const c = chuteMap.value[s.chute];
        const route = c ? c.route_no : (s.segment || "").slice(0, 3);
        if (!route) return;
        g[route] = g[route] || { route, scans: [] };
        g[route].scans.push(s);
      });
      return Object.values(g);
    });
    const sortedCount = computed(() => sorted.value.length);

    async function loadAll() {
      const [sc, ch, op, cl, sh] = await Promise.all([
        api("/api/scans?limit=200"), api("/api/chutes"),
        api("/api/bags?status=open"), api("/api/bags?status=closed"), api("/api/shifts")
      ]);
      scans.value = sc; chutes.value = ch; open.value = op; closed.value = cl; shifts.value = sh;
      if (!shift.value && sh.length) { shift.value = sh[0].shift_no; loadPlan(); }
    }

    async function doSort(id) {
      try { const r = await api("/api/scans/" + id + "/sort", { method: "POST" }); alert("已落格 " + r.chute + " 号口"); await loadAll(); }
      catch (e) { alert("落格失败：" + e.message); }
    }
    async function doBag() {
      const g = routeGroups.value.find(r => r.route === bagRoute.value);
      if (!g || !g.scans.length) return;
      try {
        const r = await api("/api/bags/add", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ route_no: g.route, scan_ids: g.scans.map(s => s.scan_id) })
        });
        alert("已加入 " + r.bag_no + "，共 " + r.parcel_count + " 件");
        bagRoute.value = "";
        await loadAll();
      } catch (e) { alert("集包失败：" + e.message); }
    }
    async function doClose(no) {
      try {
        const r = await api("/api/bags/" + encodeURIComponent(no) + "/close", { method: "POST" });
        labelModal.value = "/api/bags/" + encodeURIComponent(no) + "/label?t=" + Date.now();
        if (r && r.notified && r.notified.length) {
          alert("已封包 " + no + "，已自动通知" + r.notified.join("、") + "安排入区");
        }
        await loadAll();
      } catch (e) { alert("封包失败：" + e.message); }
    }
    async function doStage(no) {
      const slot = (slots[no] || "").trim();
      try {
        const r = await api("/api/bags/" + encodeURIComponent(no) + "/stage", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ slot: slot || null })
        });
        alert("已入区 " + r.zone + " 区 " + (r.slot || ""));
        await loadAll();
      } catch (e) { alert("入区失败：" + e.message); }
    }
    function showLabel(no) { labels[no] = "/api/bags/" + encodeURIComponent(no) + "/label?t=" + Date.now(); }
    function printLabel() { if (labelModal.value) window.open(labelModal.value, "_blank"); }
    async function loadPlan() {
      if (!shift.value) return;
      try { plan.value = await api("/api/shifts/plan?shift_no=" + encodeURIComponent(shift.value)); } catch (e) { plan.value = null; }
    }
    async function doDispatch() {
      if (!dispatchNo.value.trim()) { alert("先填发运单号"); return; }
      try {
        const r = await api("/api/shifts/" + encodeURIComponent(shift.value) + "/dispatch", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ dispatch_no: dispatchNo.value.trim(), plate: plate.value.trim() })
        });
        alert("已发运 " + (r.bags || []).length + " 个包");
        dispatchNo.value = "";
        await loadAll(); await loadPlan();
      } catch (e) { alert("发运失败：" + e.message); }
    }
    onMounted(() => { loadAll(); loadWorkers(); setInterval(loadAll, 5000); setInterval(loadWorkers, 30000); });
    return { tab, scans, open, closed, shifts, shift, plan, dispatchNo, plate, bagRoute, slots, labels, labelModal, trackRows, stageCn,
             statusCn, waits, routeGroups, sortedCount, loadAll, doSort, doBag, doClose, doStage, showLabel, loadPlan, doDispatch, printLabel,
             detail, openScan, previewImg, showPhoto, workers, cnUser };
  }
};

/* ---------------- 车辆 ---------------- */
const VehiclesView = {
  template: `
  <div>
    <h1>车辆与进出存</h1>
    <div class="sub">{{ day }} · 今天入库出库多少、哪辆车拉走了什么</div>

    <div class="cards">
      <div class="card"><div class="k">今日入库（件）</div><div class="v" style="color:#0ea5e9">{{ inv.in_qty || 0 }}</div></div>
      <div class="card"><div class="k">今日出库（件）</div><div class="v" style="color:#10b981">{{ inv.out_qty || 0 }}</div></div>
      <div class="card"><div class="k">当前结余（件）</div><div class="v" style="color:#1d4ed8">{{ inv.balance || 0 }}</div></div>
      <div class="card"><div class="k">近 7 天段码读出率</div><div class="v">{{ pct(q.read_rate) }}</div></div>
      <div class="card"><div class="k">人工改判（件）</div><div class="v" style="color:#f59e0b">{{ q.corrected || 0 }}</div></div>
      <div class="card"><div class="k">推定正确率</div><div class="v" style="color:#10b981">{{ pct(q.correct_rate) }}</div></div>
    </div>

    <div class="panel" style="margin-bottom:16px">
      <div class="row">
        <b>按车查询</b>
        <input v-model="plate" placeholder="车牌，如 川A12345" style="width:200px">
        <input type="date" v-model="day" @change="loadManifest">
        <button class="btn primary" @click="loadManifest">查询</button>
        <button class="btn" v-if="manifest.plate" @click="printManifest"><span class="ico" v-html="ICONS.print"></span>打印装车清单</button>
        <span class="sub" style="margin:0">{{ manifest.plate ? ('共 ' + (manifest.bag_count||0) + ' 袋 / ' + (manifest.parcel_count||0) + ' 件') : '点下方车辆卡片也能查' }}</span>
      </div>
      <div class="sub" style="margin-top:8px">点下方车辆卡片，路线图和装车清单会显示在卡片下方。</div>
    </div>

    <div class="panel">
      <b>车辆档案</b>
      <div class="grid" style="margin-top:12px">
        <div class="tcard" v-for="v in vehicles" :key="v.plate" @click="pick(v)" style="cursor:pointer"
             :style="{borderColor: selected && selected.plate === v.plate ? '#0ea5e9' : '#eceff7'}">
          <div style="display:flex;align-items:center;gap:10px">
            <div style="width:42px;height:42px;border-radius:12px;display:grid;place-items:center;color:#fff;font-size:18px;background:linear-gradient(135deg,#0ea5e9,#06b6d4)"><span class="ico" style="color:#fff;width:20px;height:20px" v-html="ICONS.vehicle"></span></div>
            <div><div style="font-weight:800">{{ v.plate }}</div>
              <div style="font-size:12px;color:#8b93a7">{{ v.vtype || '未登记车型' }} · 核载 {{ v.capacity || 0 }}</div></div>
            <span class="tag" style="margin-left:auto"
                  :style="v.status === '装运中' ? {background:'#ecfdf5',color:'#047857'} : {background:'#fffbeb',color:'#b45309'}">{{ v.status }}</span>
          </div>
          <div class="kv" style="margin-top:10px">司机：{{ v.driver || '未登记' }}</div>
          <div class="kv">电话：{{ v.phone || '-' }}</div>
          <div class="kv">今日：{{ v.today_bags }} 袋 / {{ v.today_parcels }} 件</div>
          <div class="sub" style="margin-top:6px;color:#1d4ed8">点击查看路线与装车清单 →</div>
        </div>
      </div>
      <div v-if="!vehicles.length" style="color:#8b93a7;text-align:center;padding:20px">还没有车辆档案</div>
    </div>

    <div v-if="selected" class="panel" style="margin-top:16px">
      <div class="row" style="flex-wrap:wrap">
        <b style="font-size:16px">{{ selected.plate }}</b>
        <span class="tag" :style="selected.status === '装运中' ? {background:'#ecfdf5',color:'#047857'} : {background:'#fffbeb',color:'#b45309'}">{{ selected.status }}</span>
        <span class="sub" style="margin:0">{{ selected.driver || '未登记司机' }} · {{ selected.phone || '-' }} · {{ selected.vtype || '' }} · {{ selected.note || '线路未登记' }}</span>
        <span class="sub" style="margin-left:auto;margin:0">{{ selected.today_bags }} 袋 / {{ selected.today_parcels }} 件</span>
      </div>

      <svg viewBox="0 0 760 400" style="width:100%;margin-top:12px;background:#f8fbff;border:1px solid var(--line);border-radius:12px">
        <defs><pattern id="vgrid" width="24" height="24" patternUnits="userSpaceOnUse">
          <path d="M24 0H0V24" fill="none" stroke="#e8f0fa"></path>
        </pattern></defs>
        <rect width="720" height="300" fill="url(#vgrid)"></rect>
        <path d="M 543.6 158.9 L 555.8 152.1 L 561.0 144.1 L 572.3 147.8 L 571.6 141.6 L 585.0 137.5 L 586.5 131.9 L 592.5 137.5 L 590.6 134.5 L 596.4 132.5 L 597.8 128.1 L 595.0 113.9 L 602.4 109.2 L 612.3 111.2 L 620.6 89.9 L 625.4 86.1 L 624.6 80.8 L 627.9 79.1 L 607.7 86.1 L 595.5 86.3 L 592.7 74.8 L 567.6 65.6 L 559.9 43.1 L 552.4 33.9 L 535.6 29.3 L 514.6 31.9 L 507.9 36.9 L 513.5 39.2 L 513.9 42.9 L 500.6 60.1 L 502.4 62.3 L 490.1 68.5 L 481.4 65.4 L 472.0 81.8 L 475.2 86.4 L 496.2 83.4 L 506.9 96.3 L 487.0 97.1 L 480.4 99.9 L 477.1 105.8 L 464.2 108.7 L 456.8 115.0 L 443.9 111.6 L 439.2 118.7 L 443.5 125.2 L 431.4 134.0 L 407.7 137.2 L 388.1 145.7 L 355.1 135.1 L 319.4 134.6 L 311.6 119.3 L 296.5 112.8 L 275.5 110.6 L 276.9 95.8 L 271.6 86.8 L 252.3 77.7 L 251.1 71.9 L 243.7 72.3 L 241.2 78.1 L 233.3 81.5 L 233.0 92.5 L 212.9 90.9 L 206.9 106.5 L 209.2 110.5 L 203.0 108.8 L 187.9 113.4 L 192.0 116.1 L 195.2 130.2 L 191.8 131.6 L 189.9 141.3 L 171.1 151.1 L 164.0 151.1 L 159.6 157.7 L 147.7 156.0 L 137.0 167.1 L 139.4 174.6 L 147.8 175.8 L 150.1 186.8 L 144.9 189.5 L 155.9 193.5 L 158.2 201.7 L 174.0 204.9 L 175.1 213.3 L 181.1 216.1 L 178.3 222.8 L 183.3 233.0 L 176.0 233.7 L 181.6 248.6 L 197.8 258.1 L 200.1 254.2 L 205.6 254.9 L 236.6 278.6 L 258.6 277.1 L 260.4 285.4 L 266.8 275.4 L 280.2 277.7 L 285.3 288.8 L 296.9 288.0 L 314.2 275.0 L 325.1 280.2 L 329.8 272.7 L 334.8 282.4 L 337.9 282.1 L 338.5 291.1 L 337.9 298.6 L 328.7 309.4 L 328.5 317.3 L 339.2 315.1 L 339.3 324.3 L 344.7 327.0 L 342.0 335.0 L 348.0 335.5 L 350.1 341.2 L 357.2 338.3 L 357.9 343.5 L 362.3 344.3 L 361.5 331.4 L 366.3 332.0 L 368.2 328.5 L 372.4 331.7 L 374.7 328.2 L 379.8 331.2 L 390.6 322.5 L 402.7 328.2 L 401.6 336.4 L 406.9 339.9 L 427.1 341.5 L 425.2 346.4 L 427.3 353.4 L 432.2 351.4 L 429.6 345.3 L 452.5 334.8 L 453.9 337.3 L 457.2 329.0 L 463.8 331.8 L 465.4 328.4 L 466.8 330.8 L 479.8 327.0 L 492.6 311.1 L 499.5 308.1 L 499.0 304.4 L 500.6 306.8 L 501.4 302.3 L 506.5 302.5 L 503.5 300.7 L 507.2 293.7 L 504.2 291.1 L 508.7 291.0 L 513.3 280.8 L 517.1 279.4 L 516.0 276.8 L 520.6 275.3 L 520.4 266.4 L 523.5 266.9 L 522.2 261.7 L 524.7 259.2 L 516.0 252.8 L 524.6 252.5 L 518.3 243.6 L 523.4 244.0 L 522.4 239.3 L 515.3 232.9 L 510.1 216.4 L 501.3 209.9 L 509.1 198.0 L 527.8 191.2 L 529.2 186.4 L 513.5 182.1 L 502.2 189.1 L 499.4 179.6 L 491.8 178.6 L 488.8 172.5 L 491.9 168.7 L 495.6 171.7 L 499.0 169.6 L 516.6 152.6 L 525.7 156.4 L 517.4 165.4 L 521.4 167.3 L 516.7 173.5 L 533.7 163.5 L 540.7 163.6 L 543.6 158.9 Z M 511.1 331.7 L 514.6 337.0 L 523.6 306.9 L 520.5 304.0 L 515.8 306.5 L 508.4 319.5 L 511.1 331.7 Z M 428.8 355.2 L 417.1 361.8 L 417.1 370.2 L 424.6 373.5 L 431.9 368.6 L 436.2 357.8 L 433.4 353.9 L 428.8 355.2 Z" transform="translate(380 200) scale(1.12) translate(-380 -200)" fill="#eef8ff" stroke="#bae6fd" stroke-width="2" opacity="0.9"></path>
        <path d="M 486.5 155.4 L 478.4 152.0 L 471.6 164.5 L 482.0 165.0 L 486.5 155.4 Z M 489.8 166.9 L 487.0 158.7 L 481.7 173.2 L 489.5 173.9 L 489.8 166.9 Z M 487.4 154.8 L 495.6 171.7 L 506.6 161.5 L 490.1 135.7 L 461.4 143.7 L 458.3 150.4 L 464.0 157.7 L 459.1 160.9 L 464.3 165.2 L 456.3 175.1 L 460.9 183.7 L 456.5 195.5 L 470.7 199.0 L 475.5 187.0 L 489.8 179.2 L 481.7 173.2 L 482.2 164.8 L 471.3 163.5 L 480.6 150.8 L 487.4 154.8 Z M 485.4 160.3 L 482.8 164.1 L 485.4 160.3 Z M 430.9 213.6 L 456.8 203.5 L 460.9 183.7 L 456.3 175.1 L 464.3 165.2 L 459.1 160.9 L 464.0 157.7 L 460.9 153.9 L 437.0 166.8 L 430.9 213.6 Z M 325.7 133.9 L 335.0 155.6 L 349.1 152.6 L 343.7 162.2 L 355.9 171.3 L 380.8 166.7 L 375.0 180.2 L 381.5 186.3 L 394.1 182.5 L 400.8 167.1 L 399.9 177.4 L 418.2 183.6 L 429.1 166.4 L 460.3 155.9 L 464.3 140.4 L 469.4 145.8 L 489.9 135.6 L 494.7 148.3 L 501.2 148.6 L 503.6 137.9 L 508.4 144.6 L 536.1 131.9 L 534.6 120.6 L 525.7 119.7 L 520.7 105.2 L 529.5 105.6 L 536.3 96.1 L 526.9 89.6 L 541.6 78.1 L 543.7 81.9 L 555.9 53.7 L 548.5 47.8 L 531.5 51.1 L 529.8 42.0 L 514.1 32.1 L 507.9 36.9 L 513.9 42.9 L 502.4 62.3 L 490.1 68.5 L 481.4 65.4 L 472.0 81.8 L 496.2 83.4 L 506.9 96.3 L 487.0 97.1 L 456.8 115.0 L 443.1 112.0 L 439.2 118.7 L 443.5 125.2 L 424.3 137.0 L 388.1 145.7 L 325.7 133.9 Z M 535.8 163.1 L 552.9 153.6 L 546.5 130.6 L 537.9 127.2 L 508.4 144.6 L 501.5 139.7 L 498.4 153.1 L 506.4 161.2 L 516.6 152.6 L 525.5 156.0 L 516.7 173.5 L 535.8 163.1 Z M 584.1 137.6 L 586.9 131.8 L 592.5 137.5 L 597.8 127.1 L 590.2 121.8 L 578.4 126.7 L 574.3 117.2 L 569.6 121.5 L 563.1 111.2 L 542.7 108.2 L 538.7 99.8 L 520.7 105.2 L 525.7 119.7 L 532.5 117.2 L 534.9 127.9 L 546.5 130.6 L 552.1 152.4 L 562.9 143.5 L 572.3 147.8 L 571.6 141.6 L 584.1 137.6 Z M 536.1 100.6 L 542.7 108.2 L 563.1 111.2 L 569.6 121.5 L 574.3 117.2 L 578.4 126.7 L 590.2 121.8 L 596.4 127.8 L 595.0 113.9 L 612.3 111.2 L 627.9 79.1 L 595.5 86.3 L 592.7 74.8 L 567.6 65.6 L 552.4 33.9 L 521.1 30.9 L 517.0 38.6 L 529.8 42.0 L 531.5 51.1 L 548.5 47.8 L 555.9 53.7 L 543.7 81.9 L 541.6 78.1 L 526.9 89.6 L 536.3 94.1 L 531.5 97.2 L 536.1 100.6 Z M 514.8 248.4 L 523.5 249.9 L 518.3 243.6 L 514.8 248.4 Z M 523.3 242.6 L 516.5 241.2 L 523.3 242.6 Z M 486.2 213.9 L 478.7 212.1 L 493.0 222.0 L 494.7 231.9 L 501.1 230.8 L 494.8 238.1 L 498.0 246.3 L 511.6 250.9 L 517.2 240.4 L 523.3 242.6 L 501.9 208.6 L 486.2 213.9 Z M 495.1 274.9 L 498.9 283.0 L 512.0 285.9 L 524.7 259.2 L 515.5 248.4 L 505.0 246.9 L 492.0 266.0 L 495.1 274.9 Z M 480.5 219.3 L 473.0 218.8 L 467.0 227.9 L 475.0 233.3 L 470.7 245.2 L 476.2 248.4 L 476.8 260.0 L 494.2 263.9 L 504.7 248.4 L 494.6 239.5 L 501.1 230.8 L 494.7 231.9 L 493.0 222.0 L 477.3 213.8 L 480.5 219.3 Z M 499.7 307.2 L 506.5 302.5 L 504.2 291.1 L 511.0 284.9 L 498.9 283.0 L 497.4 274.7 L 485.9 279.0 L 474.7 307.3 L 486.1 321.0 L 499.7 307.2 Z M 493.2 264.2 L 481.0 257.5 L 459.4 267.1 L 459.3 302.6 L 465.7 304.2 L 461.3 310.2 L 474.5 311.1 L 483.7 281.4 L 495.5 274.5 L 493.2 264.2 Z M 478.7 213.2 L 494.7 215.4 L 509.1 198.0 L 529.2 186.4 L 513.5 182.1 L 502.2 189.1 L 498.9 179.2 L 482.1 182.0 L 470.6 193.9 L 470.4 201.9 L 476.5 198.9 L 466.3 209.2 L 478.7 213.2 Z M 449.6 235.4 L 466.4 244.1 L 474.8 241.0 L 475.0 233.3 L 467.0 227.9 L 480.4 216.8 L 466.3 209.2 L 476.5 198.9 L 457.6 196.4 L 452.8 206.4 L 430.9 213.6 L 437.9 230.2 L 449.6 235.4 Z M 436.2 227.5 L 423.4 227.6 L 429.2 231.4 L 423.9 235.9 L 429.5 247.0 L 415.4 253.5 L 421.0 266.4 L 434.7 257.1 L 446.2 263.0 L 456.4 259.7 L 459.0 267.7 L 476.8 260.0 L 474.7 247.1 L 436.2 227.5 Z M 444.0 309.4 L 459.3 302.6 L 456.4 282.1 L 461.0 269.7 L 456.4 259.7 L 431.9 257.7 L 423.4 262.8 L 423.6 281.9 L 418.3 286.6 L 423.7 286.1 L 425.4 298.3 L 438.1 294.5 L 435.6 307.1 L 444.0 309.4 Z M 456.3 334.0 L 457.2 329.0 L 479.8 327.0 L 485.2 320.9 L 482.2 310.2 L 463.2 311.9 L 464.1 302.8 L 445.3 305.1 L 438.7 327.4 L 425.9 339.8 L 427.2 353.2 L 432.2 351.4 L 431.3 343.9 L 456.3 334.0 Z M 423.8 296.9 L 384.2 311.4 L 396.4 315.7 L 392.6 325.7 L 402.7 328.2 L 401.6 336.4 L 426.2 341.3 L 444.3 312.8 L 435.6 307.1 L 438.1 294.5 L 423.8 296.9 Z M 428.8 355.2 L 417.1 361.8 L 417.1 370.2 L 431.9 368.6 L 436.2 357.8 L 428.8 355.2 Z M 459.0 475.9 L 464.1 472.6 L 459.0 475.9 Z M 423.6 478.5 L 427.5 476.8 L 423.6 478.5 Z M 399.0 272.6 L 410.0 266.1 L 420.6 275.9 L 422.5 267.6 L 415.4 253.5 L 428.6 250.5 L 428.9 244.6 L 415.1 237.0 L 404.4 257.9 L 394.4 254.1 L 390.5 262.8 L 399.0 272.6 Z M 357.5 285.5 L 365.0 296.5 L 372.1 293.5 L 378.9 271.2 L 384.7 279.3 L 398.5 279.6 L 393.2 274.6 L 399.0 273.1 L 390.7 263.7 L 392.3 256.8 L 404.5 257.9 L 416.0 236.5 L 385.2 232.4 L 371.4 216.4 L 353.3 233.7 L 329.6 218.2 L 327.1 230.1 L 339.3 244.9 L 341.5 273.6 L 346.0 269.5 L 357.5 285.5 Z M 422.1 272.9 L 407.5 266.0 L 393.0 272.7 L 398.0 280.0 L 379.5 283.1 L 378.2 291.5 L 385.5 293.5 L 384.3 309.5 L 422.6 299.8 L 424.1 286.9 L 418.3 286.6 L 423.6 281.9 L 422.1 272.9 Z M 390.5 280.6 L 378.9 271.2 L 371.9 293.8 L 362.8 296.7 L 340.1 266.0 L 333.4 276.3 L 337.9 298.6 L 328.5 317.3 L 339.2 315.1 L 344.7 327.0 L 341.5 334.5 L 362.3 344.3 L 361.5 331.4 L 379.8 331.2 L 397.2 320.8 L 384.7 312.5 L 385.4 292.9 L 376.9 286.8 L 390.5 280.6 Z M 266.2 199.1 L 248.0 195.8 L 222.0 206.2 L 192.2 205.3 L 178.1 218.6 L 183.3 233.0 L 176.0 233.7 L 178.9 245.1 L 197.8 258.1 L 205.6 254.9 L 236.6 278.6 L 258.6 277.1 L 260.4 285.4 L 266.8 275.4 L 280.2 277.7 L 285.3 288.8 L 298.9 287.2 L 315.0 274.9 L 325.1 280.2 L 328.8 272.5 L 337.9 275.5 L 340.8 258.9 L 334.0 235.5 L 327.1 233.4 L 317.6 242.7 L 305.3 232.3 L 271.7 226.6 L 265.6 218.9 L 266.2 199.1 Z M 430.9 213.6 L 437.0 165.1 L 427.1 168.2 L 418.2 183.6 L 406.5 184.3 L 406.5 191.1 L 417.2 196.2 L 416.9 206.5 L 400.3 208.9 L 400.7 223.5 L 392.0 230.4 L 424.6 241.5 L 425.0 233.0 L 429.5 232.7 L 424.0 226.8 L 436.1 225.9 L 430.9 213.6 Z M 400.1 202.5 L 395.2 205.7 L 389.4 190.3 L 375.4 181.9 L 380.8 166.7 L 355.9 171.3 L 343.7 162.2 L 349.1 152.6 L 335.0 155.6 L 325.7 133.9 L 291.8 155.5 L 287.1 168.5 L 318.4 179.1 L 324.0 168.9 L 338.8 170.0 L 364.1 183.2 L 371.7 201.6 L 363.8 218.3 L 354.3 217.7 L 363.1 228.1 L 371.4 216.4 L 390.4 232.5 L 400.7 223.5 L 400.3 208.9 L 416.6 206.8 L 417.6 198.6 L 400.9 188.9 L 400.1 202.5 Z M 370.8 196.4 L 364.1 183.2 L 338.8 170.0 L 324.0 168.9 L 318.4 179.1 L 293.3 169.1 L 269.5 175.7 L 278.7 188.6 L 274.1 193.6 L 277.5 198.8 L 263.8 199.8 L 271.4 226.4 L 305.3 232.3 L 318.0 242.7 L 330.1 233.7 L 330.7 217.4 L 342.4 230.3 L 357.4 232.4 L 362.4 223.9 L 354.8 216.3 L 366.2 215.9 L 363.5 210.9 L 370.8 196.4 Z M 406.1 189.3 L 409.2 182.0 L 399.9 177.4 L 402.0 167.1 L 394.1 182.5 L 382.4 186.1 L 398.9 207.4 L 403.4 201.8 L 400.8 189.0 L 406.1 189.3 Z M 319.4 134.6 L 311.6 119.3 L 275.5 110.6 L 276.9 95.8 L 271.6 86.8 L 243.7 72.3 L 233.3 81.5 L 233.0 92.5 L 212.9 90.9 L 209.2 110.5 L 187.9 113.4 L 195.2 130.2 L 189.9 141.3 L 159.6 157.7 L 147.7 156.0 L 137.0 167.1 L 139.4 174.6 L 147.8 175.8 L 150.1 186.8 L 144.9 189.5 L 155.9 193.5 L 158.2 201.7 L 174.0 204.9 L 180.0 216.0 L 192.2 205.3 L 222.0 206.2 L 247.5 195.9 L 275.3 199.8 L 278.7 188.6 L 269.4 175.9 L 287.8 170.7 L 291.8 155.5 L 316.8 142.3 L 319.4 134.6 Z M 511.1 331.7 L 514.6 337.0 L 520.5 304.0 L 508.4 319.5 L 511.1 331.7 Z M 527.7 321.8 L 529.9 310.9 L 527.7 321.8 Z M 517.0 347.7 L 522.8 338.9 L 517.0 347.7 Z M 503.4 374.9 L 507.8 364.8 L 503.4 374.9 Z M 500.2 403.7 L 500.1 393.8 L 500.2 403.7 Z M 497.1 441.1 L 499.5 433.3 L 497.1 441.1 Z M 472.1 480.4 L 477.7 472.2 L 472.1 480.4 Z M 446.3 515.5 L 442.1 516.8 L 450.7 513.5 L 446.3 515.5 Z M 414.0 490.7 L 413.8 481.0 L 414.0 490.7 Z M 428.9 439.4 L 430.5 430.8 L 428.9 439.4 Z M 426.5 401.9 L 422.3 392.3 L 426.5 401.9 Z" transform="translate(380 200) scale(1.12) translate(-380 -200)" fill="none" stroke="#bcd7ef" stroke-width="1.2" opacity="1" pointer-events="none"></path>
        <text x="20" y="26" font-size="13" fill="#0f172a">车辆 {{ selected.plate }} · {{ selected.note || '线路未登记' }}</text>
        <text x="20" y="48" font-size="12" fill="#64748b">{{ statusText }}</text>
        <line v-if="destNode" x1="350" y1="335" :x2="destNode.x + 27" :y2="destNode.y + 13"
              stroke="#0ea5e9" stroke-width="2" class="flowline"></line>
        <g v-for="z in zoneNodes" :key="z.route" @click="selectZone(z.route)" style="cursor:pointer">
          <circle v-if="z.route === activeZone || z.route === destRoute" :cx="z.x + 27" :cy="z.y + 13" r="26"
                  :fill="z.route === activeZone ? '#10b981' : '#0ea5e9'" opacity="0.18" class="pulse"></circle>
          <rect :x="z.x" :y="z.y" width="54" height="26" rx="8" class="znode"
                :fill="z.route === activeZone ? '#10b981' : (z.route === destRoute ? '#0ea5e9' : '#fff')"
                :stroke="z.route === activeZone ? '#10b981' : (z.route === destRoute ? '#0ea5e9' : '#cbd5e1')"
                :stroke-width="z.route === activeZone || z.route === destRoute ? 2.5 : 1.5"></rect>
          <text :x="z.x + 27" :y="z.y + 17" text-anchor="middle" font-size="12"
                :font-weight="z.route === activeZone || z.route === destRoute ? 700 : 400"
                :fill="(z.route === activeZone || z.route === destRoute) ? '#fff' : '#64748b'">{{ z.label }}</text>
        </g>
        <circle cx="350" cy="335" r="16" fill="#1d4ed8" opacity="0.15" class="pulse"></circle>
        <circle cx="350" cy="335" r="9" fill="#1d4ed8"></circle>
        <text x="350" y="360" text-anchor="middle" font-size="12" fill="#1d4ed8">仓库</text>
        <text v-if="destNode" :x="destNode.x + 27" :y="destNode.y - 8" text-anchor="middle"
              font-size="12" fill="#0e7490">{{ selected.note }}</text>
        <text v-else x="350" y="353" text-anchor="middle" font-size="12" fill="#94a3b8">线路未登记</text>
      </svg>

      <div style="margin-top:18px">
        <div style="display:flex;justify-content:space-between;font-size:12px;color:#4b5563;margin-bottom:8px">
          <span>仓库</span>
          <span>下游分拣中心</span>
        </div>
        <div style="position:relative;height:8px;background:#e5edf7;border-radius:4px">
          <div :style="{width: progress + '%', height:'100%', borderRadius:'4px', background:'linear-gradient(90deg,#0ea5e9,#06b6d4)'}"></div>
          <div style="position:absolute;inset:0;display:flex;justify-content:space-between;align-items:center;padding:0 -4px">
            <span v-for="m in milestones" :key="m.p"
                  :style="{width:'14px',height:'14px',borderRadius:'50%',flex:'0 0 14px',background:progress >= m.p ? '#0ea5e9' : '#fff',
                           border:'2px solid ' + (progress >= m.p ? '#0ea5e9' : '#cbd5e1'), display:'grid', placeItems:'center'}">
              <span :style="{width:'4px',height:'4px',borderRadius:'50%',background:progress >= m.p ? '#fff' : '#cbd5e1'}"></span>
            </span>
          </div>
        </div>
        <div style="display:flex;justify-content:space-between;margin-top:8px">
          <div v-for="m in milestones" :key="'lb'+m.p" style="flex:1;text-align:center">
            <div :style="{fontSize:'11px',fontWeight: progress >= m.p ? 700 : 400, color: progress >= m.p ? '#0369a1' : '#94a3b8'}">{{ m.p }}%</div>
            <div style="font-size:10px;color:#94a3b8">{{ m.label }}</div>
          </div>
        </div>
      </div>

      <div class="sub" style="margin-top:8px">{{ statusText }}</div>

      <div v-if="zoneInfo" class="kv" style="background:#ecfdf5;border:1px solid #a7f3d0;border-radius:10px;padding:8px 10px;margin-top:8px">
        <b>{{ zoneInfo.zone }}</b>：{{ zoneInfo.provinces || '-' }} · 在库 {{ zoneInfo.bags }} 袋 {{ zoneInfo.parcels }} 件 · 今日发运 {{ zoneInfo.today_shipped }} 袋
      </div>

      <table v-if="manifest.bags && manifest.bags.length" style="margin-top:12px">
        <thead><tr><th>袋号</th><th>大区</th><th>货位</th><th>件数</th><th>发运时间</th></tr></thead>
        <tbody>
          <tr v-for="b in manifest.bags" :key="b.bag_no">
            <td><b>{{ b.bag_no }}</b></td><td>{{ b.zone || '-' }}</td><td>{{ b.slot || '-' }}</td>
            <td>{{ b.parcel_count }}</td><td>{{ (b.shipped_at||'').replace('T',' ').slice(5,16) }}</td>
          </tr>
        </tbody>
      </table>
      <div v-else style="color:#8b93a7;text-align:center;padding:18px">
        这辆车 {{ day }} 还没有装车记录，当前状态：{{ selected.status }}
      </div>
    </div>
  </div>`,
  setup() {
    const day = ref(today());
    const plate = ref("");
    const inv = ref({});
    const q = ref({});
    const vehicles = ref([]);
    const manifest = ref({});
    const selected = ref(null);
    const pct = (x) => Math.round((x || 0) * 100) + "%";
    const zoneNodes = [
      { route: "DB", label: "东北", x: 520, y: 105 },
      { route: "XB", label: "西北", x: 262, y: 160 },
      { route: "HB", label: "华北", x: 445, y: 165 },
      { route: "HD", label: "华东", x: 485, y: 225 },
      { route: "HZ", label: "华中", x: 415, y: 245 },
      { route: "XN", label: "西南", x: 330, y: 285 },
      { route: "HN", label: "华南", x: 440, y: 310 }
    ];
    const ROUTE_OF_NOTE = { "东北": "DB", "西北": "XB", "华北": "HB", "华东": "HD", "华中": "HZ", "西南": "XN", "华南": "HN" };
    const destRoute = computed(() => {
      const note = (selected.value && selected.value.note) || "";
      for (const k in ROUTE_OF_NOTE) if (note.indexOf(k) >= 0) return ROUTE_OF_NOTE[k];
      return "";
    });
    const destNode = computed(() => zoneNodes.find(z => z.route === destRoute.value) || null);
    const activeZone = ref("");
    const zoneInfo = ref(null);
    async function loadZoneInfo(route) {
      if (!route) { zoneInfo.value = null; return; }
      try { zoneInfo.value = await api("/api/zone-info?route=" + encodeURIComponent(route)); }
      catch (e) { zoneInfo.value = null; }
    }
    async function selectZone(route) {
      activeZone.value = route;
      await loadZoneInfo(route);
    }
    const progress = computed(() => (selected.value && selected.value.status === "装运中" ? 55 : 0));
    const milestones = [
      { p: 0, label: "仓库" },
      { p: 25, label: "装车" },
      { p: 50, label: "发车" },
      { p: 75, label: "在途" },
      { p: 100, label: "到达" }
    ];
    const statusText = computed(() => {
      if (!selected.value) return "";
      if (selected.value.status === "装运中") {
        const t = (selected.value.last_departed || "").replace("T", " ").slice(11, 16);
        return "已于 " + t + " 发车，正在前往下游分拣中心";
      }
      return "今天还没有发车记录，等待装运";
    });

    async function loadBase() {
      inv.value = await api("/api/inventory/today");
      q.value = await api("/api/stats/segment_quality?days=7");
      vehicles.value = await api("/api/vehicles");
    }
    async function loadManifest() {
      if (!plate.value.trim()) return;
      manifest.value = await api("/api/vehicles/" + encodeURIComponent(plate.value.trim()) + "?date=" + day.value);
      if (manifest.value.plate) {
        const v = vehicles.value.find(x => x.plate === manifest.value.plate);
        selected.value = v || { plate: manifest.value.plate, status: "待装运", today_bags: 0, today_parcels: 0 };
        activeZone.value = "";
        await loadZoneInfo(destRoute.value);
      }
    }
    function pick(v) {
      selected.value = typeof v === "string" ? { plate: v, status: "待装运" } : v;
      plate.value = selected.value.plate;
      activeZone.value = "";
      zoneInfo.value = null;
      loadManifest();
    }
    function printManifest() {
      window.open("/manifest-print?plate=" + encodeURIComponent(manifest.value.plate) + "&date=" + encodeURIComponent(day.value), "_blank");
    }
    onMounted(loadBase);
    return { day, plate, inv, q, vehicles, manifest, selected, statusText, progress,
             zoneNodes, destRoute, destNode, activeZone, zoneInfo, selectZone, milestones,
             pct, loadManifest, pick, printManifest };
  }
};

/* ---------------- 统计 ---------------- */
const KIND_COLOR = { "复核": "#f59e0b", "改判": "#3b82f6", "驳回": "#ef4444", "长期待定": "#0f766e", "转运": "#10b981" };

const StatsView = {
  template: `
  <div>
    <h1>数据统计</h1>
    <div class="sub">{{ dayText }} · 近 {{ days }} 天异常件情况</div>

    <div class="cards">
      <a class="card" href="#/stats-hub?tab=exceptions" style="text-decoration:none;color:inherit">
        <div class="k">近 {{ days }} 天异常</div><div class="v">{{ total }}</div>
        <div class="ksub">来源：复核 / 改判 / 驳回 / 转运记录</div></a>
      <a class="card" href="#/stats-hub?tab=exceptions" style="text-decoration:none;color:inherit">
        <div class="k">今天</div><div class="v">{{ todayTotal }}</div>
        <div class="ksub">今天 00:00 到现在</div></a>
      <a class="card" href="#/water" style="text-decoration:none;color:inherit">
        <div class="k">待定区积压</div><div class="v" :style="{color: pz.alert ? '#b91c1c' : '#1d4ed8'}">{{ pz.count || 0 }}</div>
        <div class="ksub">00- 开头货位，超 48 小时标红</div></a>
      <a class="card" href="#/resources?tab=vehicles" style="text-decoration:none;color:inherit">
        <div class="k">段码推定正确率</div><div class="v" style="color:#10b981">{{ pct(q.correct_rate) }}</div>
        <div class="ksub">= 1 - 人工改判率，近 {{ days }} 天</div></a>
    </div>
    <div class="sub" style="margin:6px 0 14px">
      数据口径：异常件按发生时间统计，识别质量按近 {{ days }} 天识别量统计；更早的数据请到
      <a href="#/stats-hub?tab=exceptions" style="color:#1d4ed8">异常页</a> 按日期查，或直接问助手“11 月 28 日有哪些异常件”。
    </div>

    <div class="panel" style="margin-top:16px">
      <div class="row"><b>今日作业进度</b><span class="sub" style="margin:0">到件 → 落格 → 集包 → 发运</span></div>
      <div v-for="x in funnel" :key="x.name" class="fbar">
        <span class="fname">{{ x.name }}</span>
        <div class="ftrack"><i :style="{width: x.pct + '%', background: x.color}"></i></div>
        <b class="fval">{{ x.value }}</b>
        <span class="fpct">{{ x.pct }}%</span>
      </div>
    </div>

    <div class="row">
      <span class="filter" :class="{on: days === 7}" @click="setDays(7)">近 7 天</span>
      <span class="filter" :class="{on: days === 14}" @click="setDays(14)">近 14 天</span>
      <span class="filter" :class="{on: days === 30}" @click="setDays(30)">近 30 天</span>
      <span class="sub" style="margin-left:auto;margin:0">按占比看，不按条数看</span>
    </div>

    <div class="panel" style="display:flex;gap:28px;align-items:center;flex-wrap:wrap">
      <div style="flex:0 0 260px;text-align:center">
        <svg width="260" height="260" viewBox="0 0 260 260">
          <circle cx="130" cy="130" r="86" fill="none" stroke="#f1f5f9" stroke-width="30"></circle>
          <circle v-for="s in donut" :key="s.kind"
                  cx="130" cy="130" r="86" fill="none"
                  :stroke="s.color" stroke-width="30"
                  :stroke-dasharray="s.dash + ' ' + (CIRC - s.dash)"
                  :stroke-dashoffset="s.offset"
                  transform="rotate(-90 130 130)"
                  stroke-linecap="butt"></circle>
          <text x="130" y="122" text-anchor="middle" font-size="13" fill="#8b93a7">异常总数</text>
          <text x="130" y="156" text-anchor="middle" font-size="32" font-weight="800" fill="#111827">{{ total }}</text>
        </svg>
      </div>

      <div style="flex:1;min-width:260px">
        <div v-for="s in donut" :key="s.kind" style="display:flex;align-items:center;gap:10px;margin-bottom:10px">
          <span :style="{width:'12px',height:'12px',borderRadius:'4px',background:s.color,flex:'0 0 12px'}"></span>
          <span style="width:76px;font-size:13px">{{ s.kind }}</span>
          <span style="flex:1;color:#8b93a7;font-size:12.5px">{{ s.count }} 条</span>
          <b style="font-size:14px">{{ s.pct }}%</b>
        </div>
        <div v-if="!donut.length" style="color:#8b93a7;text-align:center;padding:20px">这段时间没有异常记录</div>

        <div style="margin-top:18px;border-top:1px dashed #eceff7;padding-top:14px">
          <div style="font-weight:700;margin-bottom:8px">几项关键比例</div>
          <div class="kv">复核率：<b>{{ rate.review }}%</b>（复核 {{ kindCounts['复核'] || 0 }} 件 / 识别 {{ totalScans }} 件）</div>
          <div class="kv">改判率：<b>{{ rate.change }}%</b>（改判 {{ kindCounts['改判'] || 0 }} 件 / 复核件）</div>
          <div class="kv">驳回率：<b>{{ rate.reject }}%</b>（驳回 {{ kindCounts['驳回'] || 0 }} 件 / 识别 {{ totalScans }} 件）</div>
          <div class="kv">段码正确率：<b style="color:#059669">{{ rate.correct }}%</b></div>
        </div>
      </div>
    </div>

    <div class="panel" style="margin-top:16px">
      <div class="row">
        <b>助手分析</b>
        <span class="sub" style="margin:0">根据当前异常、积压、识别质量给建议</span>
        <button class="btn primary" style="margin-left:auto" :disabled="analyzing" @click="analyze">{{ analyzing ? '分析中…' : '让助手看看' }}</button>
      </div>
      <div v-if="adviceBasis" class="kv" style="margin-top:8px;color:#94a3b8">依据：{{ adviceBasis }}</div>
      <div v-if="advice.length" style="margin-top:10px">
        <div v-for="(a, i) in advice" :key="i" class="kv" style="display:flex;gap:8px">
          <span style="color:#0ea5e9">·</span><span>{{ a }}</span>
        </div>
      </div>
      <div v-else style="color:#8b93a7;font-size:13px;margin-top:8px">点“让助手看看”，会根据当前数据给几条可执行建议。</div>
    </div>

    <div class="panel" style="margin-top:16px">
      <div class="row"><b>每日异常趋势</b><span class="sub" style="margin:0">只统计异常件，不代表整体出错率；鼠标悬停看当天数值</span></div>
      <div style="overflow-x:auto">
        <svg :width="width" :height="CH" :viewBox="'0 0 ' + width + ' ' + CH">
          <defs>
            <linearGradient id="areaGrad" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#0ea5e9" stop-opacity="0.35"></stop>
              <stop offset="100%" stop-color="#0ea5e9" stop-opacity="0.02"></stop>
            </linearGradient>
          </defs>
          <line v-for="t in yTicks" :key="'y'+t.v" :x1="34" :y1="t.y" :x2="width - 16" :y2="t.y"
                stroke="#eef2f8" stroke-width="1"></line>
          <text v-for="t in yTicks" :key="'yt'+t.v" :x="4" :y="t.y + 4" font-size="10" fill="#94a3b8">{{ t.v }}</text>
          <path :d="areaPath" fill="url(#areaGrad)"></path>
          <polyline class="draw-line" :points="linePoints" fill="none" stroke="#0ea5e9" stroke-width="2.5" stroke-linejoin="round"></polyline>
          <g v-for="d in chart" :key="d.date">
            <circle :cx="d.cx" :cy="d.cy" r="4" fill="#fff" stroke="#0ea5e9" stroke-width="2">
              <title>{{ d.date }}：{{ d.total }} 件</title>
            </circle>
            <text :x="d.cx" :y="d.cy - 10" text-anchor="middle" font-size="11" fill="#0f172a">{{ d.total || '' }}</text>
            <text :x="d.cx" :y="CH - 8" text-anchor="middle" font-size="10" fill="#8b93a7">{{ d.label }}</text>
          </g>
        </svg>
      </div>
    </div>
  </div>`,
  setup() {
    const days = ref(7);
    const trend = ref([]);
    const pz = ref({});
    const q = ref({});
    const viewDay = ref("");

    const now = new Date();
    const week = ["日", "一", "二", "三", "四", "五", "六"][now.getDay()];
    const dayText = now.getFullYear() + " 年 " + (now.getMonth() + 1) + " 月 " + now.getDate() + " 日 星期" + week;

    const width = computed(() => Math.max(720, trend.value.length * 46));
    const CH = 210;
    const advice = ref([]);
    const adviceBasis = ref("");
    const analyzing = ref(false);
    const yTicks = computed(() => {
      const max = Math.max(1, ...trend.value.map(d => d.total));
      return [max, Math.round(max / 2), 0].map(v => ({ v, y: 24 + (1 - v / max) * 130 }));
    });
    const areaPath = computed(() => {
      if (!chart.value.length) return "";
      const pts = chart.value;
      const base = 24 + 130;
      let d = "M" + pts[0].cx + "," + base;
      pts.forEach(p => { d += " L" + p.cx + "," + p.cy; });
      d += " L" + pts[pts.length - 1].cx + "," + base + " Z";
      return d;
    });
    async function analyze() {
      analyzing.value = true;
      try {
        const r = await api("/api/stats/analysis?days=" + days.value);
        advice.value = r.tips || [];
        adviceBasis.value = r.basis || "";
      } catch (e) { alert("分析失败：" + e.message); }
      finally { analyzing.value = false; }
    }
    const totalScans = ref(0);
    const CIRC = 2 * Math.PI * 86;

    const chart = computed(() => {
      const max = Math.max(1, ...trend.value.map(d => d.total));
      const step = trend.value.length > 1 ? (width.value - 60) / (trend.value.length - 1) : 0;
      return trend.value.map((d, i) => ({
        date: d.date,
        cx: 30 + i * step,
        cy: 24 + Math.round((1 - d.total / max) * 130),
        total: d.total,
        label: d.date.slice(5)
      }));
    });
    const linePoints = computed(() => chart.value.map(d => d.cx + "," + d.cy).join(" "));

    const donut = computed(() => {
      const kinds = kindCounts.value;
      const total = Object.values(kinds).reduce((a, b) => a + b, 0);
      if (!total) return [];
      let acc = 0;
      return Object.keys(kinds).map(k => {
        const count = kinds[k];
        const dash = (count / total) * CIRC;
        const seg = { kind: k, count, color: KIND_COLOR[k] || "#0ea5e9",
                      dash: Math.max(0, dash - 1), offset: -acc,
                      pct: Math.round(count / total * 100) };
        acc += dash;
        return seg;
      });
    });

    const rate = computed(() => {
      const k = kindCounts.value;
      const total = totalScans.value || 0;
      const reviewed = k["复核"] || 0;
      const changed = k["改判"] || 0;
      const rejected = k["驳回"] || 0;
      const pct = (a, b) => b ? Math.round(a / b * 1000) / 10 : 0;
      return {
        review: pct(reviewed, total),
        change: pct(changed, reviewed),
        reject: pct(rejected, total),
        correct: Math.round((q.value.correct_rate || 0) * 1000) / 10
      };
    });

    const total = computed(() => trend.value.reduce((a, d) => a + d.total, 0));
    const todayTotal = computed(() => {
      const t = today();
      const row = trend.value.find(d => d.date === t);
      return row ? row.total : 0;
    });

    const kindCounts = computed(() => {
      const out = {};
      trend.value.forEach(d => {
        if (viewDay.value && d.date !== viewDay.value) return;
        Object.keys(d.kinds || {}).forEach(k => { out[k] = (out[k] || 0) + d.kinds[k]; });
      });
      return out;
    });
    const kindMax = computed(() => Math.max(1, ...Object.values(kindCounts.value)));
    const funnelData = ref({});
    const funnel = computed(() => {
      const d = funnelData.value || {};
      const base = Math.max(1, Number(d.arrived || 0));
      const row = (name, v, color) => {
        const n = Number(v || 0);
        return { name, value: n, color, pct: Math.min(100, Math.round(n / base * 100)) };
      };
      return [row("到件", d.arrived, "#0ea5e9"), row("落格", d.sorted, "#6366f1"),
              row("集包", d.bagged, "#0891b2"), row("发运", d.shipped, "#10b981")];
    });

    const pct = (x) => Math.round((x || 0) * 100) + "%";

    async function load() {
      trend.value = await api("/api/exceptions/trend?days=" + days.value);
      try { pz.value = await api("/api/stats/pending-zone"); } catch (e) { pz.value = {}; }
      try { funnelData.value = await api("/api/stats/funnel"); } catch (e) { funnelData.value = {}; }
      try {
        q.value = await api("/api/stats/segment_quality?days=" + days.value);
        totalScans.value = q.value.total_scans || 0;
      } catch (e) { q.value = {}; totalScans.value = 0; }
    }
    function setDays(n) { days.value = n; viewDay.value = ""; load(); }
    function openDay(d) { viewDay.value = (viewDay.value === d ? "" : d); }

    onMounted(load);
    return { days, trend, pz, q, viewDay, dayText, width, CH, yTicks, areaPath, chart, linePoints, total, todayTotal,
             advice, adviceBasis, analyzing, analyze,
             kindCounts, kindMax, pct, setDays, openDay, KIND_COLOR,
             donut, rate, totalScans, CIRC, funnel, funnelData };
  }
};

/* ---------------- 路由 ---------------- */
const KNOWN = ["/dashboard", "/water", "/weigh", "/messages", "/documents", "/lookup", "/demo", "/resources", "/logs",
               "/docs-hub", "/stats-hub", "/monitor-hub", "/recognition-hub", "/water-hub", "/review", "/sort", "/vehicles", "/stats", "/exceptions", "/team", "/monitor", "/assistant"];
const START = KNOWN.indexOf(location.pathname) >= 0 ? location.pathname : "/dashboard";
if (!location.hash) history.replaceState(null, "", location.pathname + "#" + START);

const UpstreamView = {
  template: `
  <div>
    <div class="panel" style="margin-bottom:14px">
      <div class="row" style="flex-wrap:wrap">
        <b>到件核对</b>
        <input type="date" v-model="day" @change="load" style="padding:7px 10px;border:1px solid var(--line);border-radius:10px">
        <input v-model="scan" placeholder="扫 / 输包牌号，如 JN001-20261202-001" class="sinput" style="width:280px"
               @keyup.enter="openBag(scan)">
        <button class="btn primary" @click="openBag(scan)">核对</button>
        <span class="sub" style="margin-left:auto;margin:0">扫包牌号 → 调出这包明细 → 逐件与识别结果对照</span>
      </div>
    </div>

    <div style="display:flex;gap:14px;align-items:flex-start;flex-wrap:wrap">
      <div class="panel" style="flex:0 0 340px;width:340px;max-height:72vh;overflow:auto">
        <div class="row"><b>今天到的包</b><span class="tag">{{ bags.length }}</span></div>
        <div v-for="b in bags" :key="b.bag_no" class="tcard"
             :style="{cursor:'pointer', marginTop:'8px', borderColor: bag && bag.bag_no === b.bag_no ? '#0ea5e9' : '#eceff7'}"
             @click="pick(b.bag_no)">
          <div class="row"><b>{{ b.bag_no }}</b>
            <span class="tag" :style="b.checked_at ? 'background:#ecfdf5;color:#047857' : 'background:#fffbeb;color:#b45309'">
              {{ b.checked_at ? '已核对' : '待到件' }}
            </span>
          </div>
          <div class="kv">{{ b.source || '-' }} · {{ b.plate || '-' }}</div>
          <div class="kv">明细 {{ b.parcel_rows }} 件 · 匹配 {{ b.matched || 0 }} · 缺 {{ b.missing || 0 }}</div>
        </div>
        <div v-if="!bags.length" style="color:#8b93a7;text-align:center;padding:20px">这一天没有上游到件包</div>
      </div>

      <div class="panel" style="flex:1;min-width:340px">
        <div v-if="previewImg" class="modal-mask" @click.self="previewImg = ''">
      <div class="modal-box" style="max-width:900px">
        <img :src="previewImg" style="width:100%;border-radius:10px">
        <div class="row" style="margin-top:10px;justify-content:flex-end">
          <button class="btn" @click="previewImg = ''">关闭</button>
        </div>
      </div>
    </div>

    <div v-if="bag">
          <div class="row" style="flex-wrap:wrap">
            <b style="font-size:16px">{{ bag.bag_no }}</b>
            <span class="tag">{{ bag.source || '-' }}</span>
            <span class="sub" style="margin:0">车牌
              <a v-if="bag.plate" :href="'#/resources?tab=vehicles'" style="color:#1d4ed8">{{ bag.plate }}</a>
              <span v-else>-</span>
              · 月台 {{ bag.dock || '-' }} · 到达 {{ bag.arrive_time || '-' }}</span>
            <span class="sub" style="margin-left:auto;margin:0">{{ bag.pieces }} 件 · {{ bag.weight || '-' }} kg · 封签 {{ bag.seal_status || '-' }}</span>
            <img v-if="bag.image_path" :src="bag.image_path" @click="previewImg = bag.image_path"
                 style="width:64px;height:44px;object-fit:cover;border-radius:6px;border:1px solid var(--line);cursor:zoom-in"
                 title="点开随车单">
            <button class="btn" style="padding:4px 10px;font-size:12px" @click="pickImage">{{ bag.image_path ? '换随车单' : '上传随车单' }}</button>
            <input ref="imageInput" type="file" accept="image/*" style="display:none" @change="uploadImage">
          </div>

          <div class="row" style="margin-top:10px;flex-wrap:wrap;gap:8px">
            <span class="kv" style="margin:0">明细 <b>{{ items.length }}</b> 件</span>
            <span class="kv" style="margin:0">一致率 <b style="color:#047857">{{ rate }}%</b>（匹配 {{ matched }}）</span>
            <span v-if="missing" class="kv" style="margin:0;color:#b91c1c">未识别 {{ missing }}</span>
            <span v-if="segmentMismatch" class="kv" style="margin:0;color:#b45309">段码不一致 {{ segmentMismatch }}</span>
            <button class="btn" style="margin-left:auto" :disabled="!!bag.checked_at" @click="markChecked">
              {{ bag.checked_at ? '已核对 ' + bag.checked_at.slice(5,16) : '标记已核对' }}
            </button>
          </div>

          <table style="margin-top:12px;font-size:12.5px">
            <thead><tr><th>#</th><th>运单号</th><th>上游段码</th><th>系统段码</th><th>状态</th><th>扫描时间</th><th>结果</th></tr></thead>
            <tbody>
              <tr v-for="(it, i) in items" :key="it.biz_no + i">
                <td>{{ i + 1 }}</td>
                <td>{{ it.biz_no }}</td>
                <td>{{ it.segment_up || '-' }}</td>
                <td>{{ it.segment_sys || '-' }}</td>
                <td>{{ statusText(it.status) }}</td>
                <td>{{ it.created_at ? it.created_at.replace('T',' ').slice(5,16) : '-' }}</td>
                <td>
                  <span v-if="!it.ok" style="color:#b91c1c">未识别</span>
                  <span v-else-if="!it.segment_ok" style="color:#b45309">段码不一致</span>
                  <span v-else style="color:#047857">匹配</span>
                </td>
              </tr>
              <tr v-if="!items.length"><td colspan="7" style="text-align:center;color:#8b93a7">这包没有明细</td></tr>
            </tbody>
          </table>
        </div>
        <div v-else style="color:#8b93a7;text-align:center;padding:40px">左边选一个包，或扫包牌号</div>
      </div>
    </div>
  </div>`,
  setup() {
    const day = ref(new Date().toISOString().slice(0, 10));
    const bags = ref([]);
    const bag = ref(null);
    const items = ref([]);
    const scan = ref("");
    const matched = computed(() => items.value.filter(x => x.ok).length);
    const missing = computed(() => items.value.filter(x => !x.ok).length);
    const segmentMismatch = computed(() => items.value.filter(x => x.ok && !x.segment_ok).length);
    const rate = computed(() => items.value.length ? Math.round(matched.value / items.value.length * 1000) / 10 : 0);
    const STATUS_CN = { stored: "已入库", pending_review: "待复核", rejected: "已驳回", sorted: "已落格", bagged: "已集包", staged: "已入区", shipped: "已发运" };
    const statusText = (s) => STATUS_CN[s] || s || "未识别";
    const previewImg = ref("");
    const imageInput = ref(null);
    function pickImage() { imageInput.value && imageInput.value.click(); }
    async function uploadImage(ev) {
      const f = ev.target.files && ev.target.files[0];
      ev.target.value = "";
      if (!f || !bag.value) return;
      const b64 = await new Promise((res, rej) => {
        const fr = new FileReader(); fr.onload = () => res(fr.result); fr.onerror = rej; fr.readAsDataURL(f);
      });
      try {
        const r = await api("/api/upstream/bag/" + encodeURIComponent(bag.value.bag_no) + "/image",
          { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ content: b64, filename: f.name }) });
        bag.value.image_path = r.image_path;
      } catch (e) { alert("上传失败：" + e.message); }
    }

    async function load() {
      try { bags.value = await api("/api/upstream/bags?date=" + day.value); } catch (e) { bags.value = []; }
    }
    async function pick(bagNo) {
      try {
        const r = await api("/api/upstream/bag/" + encodeURIComponent(bagNo));
        bag.value = r.bag; items.value = r.items || [];
      } catch (e) { alert("读包失败：" + e.message); }
    }
    function openBag(bagNo) {
      const q = (bagNo || "").trim();
      if (!q) return;
      const hit = bags.value.find(b => b.bag_no === q);
      if (!hit) { alert("今天没有这个包牌号：" + q); return; }
      pick(q);
    }
    async function markChecked() {
      if (!bag.value) return;
      try {
        await api("/api/upstream/bag/" + encodeURIComponent(bag.value.bag_no) + "/check", { method: "POST" });
        await load(); await pick(bag.value.bag_no);
      } catch (e) { alert("标记失败：" + e.message); }
    }
    onMounted(load);
    return { day, bags, bag, items, scan, matched, missing, segmentMismatch, rate,
             previewImg, imageInput, pickImage, uploadImage, statusText,
             load, pick, openBag, markChecked };
  }
};

const DocsHub = {
  template: `
  <div>
    <h1>单据与过磅</h1>
    <div class="sub">入库单、出库单、随车单与过磅记录，一页处理</div>
    <div class="row">
      <span class="filter" :class="{on: tab === 'docs'}" @click="tab = 'docs'">库单</span>
      <span class="filter" :class="{on: tab === 'upstream'}" @click="tab = 'upstream'">到件核对</span>
      <span class="filter" :class="{on: tab === 'weigh'}" @click="tab = 'weigh'">过磅</span>
    </div>
    <div class="embed-view">
      <component :is="tab === 'docs' ? 'DocumentsView' : (tab === 'upstream' ? 'UpstreamView' : 'WeighView')"></component>
    </div>
  </div>`,
  components: { DocumentsView, UpstreamView, WeighView },
  setup() {
    const m = (location.hash || "").match(/[?&]tab=(docs|upstream|weigh)/);
    const tab = ref(m ? m[1] : "docs");
    return { tab };
  }
};

const StatsHub = {
  template: `
  <div>
    <h1>统计与日志</h1>
    <div class="sub">看数据、查异常、翻操作记录，一页到底</div>
    <div class="row">
      <span class="filter" :class="{on: tab === 'stats'}" @click="tab = 'stats'">数据统计</span>
      <span class="filter" :class="{on: tab === 'exceptions'}" @click="tab = 'exceptions'">异常记录</span>
      <span class="filter" :class="{on: tab === 'logs'}" @click="tab = 'logs'">系统日志</span>
    </div>
    <div class="embed-view">
      <component :is="tab === 'stats' ? 'StatsView' : (tab === 'exceptions' ? 'ExceptionsView' : 'LogsView')"></component>
    </div>
  </div>`,
  components: { StatsView, ExceptionsView },
  setup() {
    const m = (location.hash || "").match(/[?&]tab=(stats|exceptions|logs)/);
    const tab = ref(m ? m[1] : "stats");
    return { tab };
  }
};


const StorageView = {
  template: `
  <div>
    <div class="row">
      <b style="font-size:17px">暂存区实时监控 · 昆明仓</b>
      <span class="sub" style="margin:0">正式数据，不含测试件</span>
      <span class="tag" style="margin-left:auto">{{ used }} / {{ total }} 占用</span>
      <button class="btn" @click="load">刷新</button>
    </div>
    <div class="row" style="margin-top:10px">
      <span class="filter" :class="{on: mode === 'parcel'}" @click="setMode('parcel')">收货/复核暂存位</span>
      <span class="filter" :class="{on: mode === 'bag'}" @click="setMode('bag')">入区袋暂存位</span>
    </div>
    <div class="shelf-zone-tabs">
      <span v-for="z in zones" :key="z" class="filter" :class="{on: zone === z}" @click="zone = z">{{ z }}</span>
    </div>
    <div class="sub" style="margin:8px 0 0">
      {{ mode === 'bag' ? '编号 B-区-R排-位，如 B-XN-R1-03' : '编号 区-R排-位，如 XN-R1-03' }}
      · 每个区 3 个货架 × 12 个货位 · 每格 1 件
    </div>
    <div class="shelf-racks" style="margin-top:12px">
      <div v-for="r in racks" :key="r.zone + '-' + r.rack" class="shelf-rack">
        <div class="shelf-head">
          <b>昆明仓 · {{ r.zone }} · {{ r.rack }}货架</b>
          <span>{{ r.used }} / {{ r.total }} 个位置已占用</span>
        </div>
        <div class="shelf-slots">
          <span v-for="x in r.slots" :key="x.code" :class="['shelf-slot', {on: x.used}]"
                :title="x.code + (x.used ? ' · 已占用' : ' · 空闲')">{{ x.no }}</span>
        </div>
      </div>
      <div v-if="!racks.length" class="sub" style="padding:16px">暂无暂存位数据</div>
    </div>
    <div class="legend" style="margin-top:12px">
      <span><i style="background:#0ea5e9"></i> 已占用</span>
      <span><i style="background:#fff;border:1px solid #dbe4f0"></i> 空闲</span>
      <span>蓝色格内数字为货位号</span>
    </div>
  </div>`,
  setup() {
    const mode = ref("parcel");
    const rows = ref([]);
    const zone = ref("全部");
    const zones = computed(() => ["全部"].concat(Array.from(new Set(rows.value.map(x => x.zone || "待定")))));
    const racks = computed(() => {
      const grouped = {};
      rows.value.filter(x => zone.value === "全部" || x.zone === zone.value).forEach(x => {
        const key = (x.zone || "待定") + "|" + (x.rack || "");
        grouped[key] = grouped[key] || { zone: x.zone || "待定", rack: x.rack || "", slots: [] };
        grouped[key].slots.push({ code: x.code, no: x.no, used: Number(x.used || 0) > 0 });
      });
      return Object.values(grouped).map(r => {
        r.slots.sort((a, b) => String(a.no).localeCompare(String(b.no)));
        r.total = r.slots.length;
        r.used = r.slots.filter(x => x.used).length;
        return r;
      });
    });
    const used = computed(() => rows.value.filter(x => Number(x.used || 0) > 0).length);
    const total = computed(() => rows.value.length);
    async function load() {
      try {
        rows.value = await api(mode.value === "bag" ? "/api/stats/bag-slots" : "/api/stats/shelves");
        if (!zones.value.includes(zone.value)) zone.value = "全部";
      } catch (e) { rows.value = []; }
    }
    function setMode(m) { mode.value = m; zone.value = "全部"; load(); }
    onMounted(() => { load(); setInterval(load, 15000); });
    return { mode, rows, zone, zones, racks, used, total, load, setMode };
  }
};

const WaterHub = {
  template: `
  <div>
    <h1>水位与排班</h1>
    <div class="sub">看格口堵不堵、人够不够，缺人直接调度</div>
    <div class="row">
      <span class="filter" :class="{on: tab === 'water'}" @click="tab = 'water'">格口水位</span>
      <span class="filter" :class="{on: tab === 'storage'}" @click="tab = 'storage'">暂存区</span>
      <span class="filter" :class="{on: tab === 'team'}" @click="tab = 'team'">人员排班</span>
    </div>
    <div class="embed-view">
      <component :is="tab === 'water' ? 'WaterView' : (tab === 'storage' ? 'StorageView' : 'TeamView')"></component>
    </div>
  </div>`,
  components: { WaterView, StorageView, TeamView },
  setup() {
    const m = (location.hash || "").match(/[?&]tab=(water|storage|team)/);
    const tab = ref(m ? m[1] : "water");
    return { tab };
  }
};

const FlowDemoView = {
  template: `
  <div class="demo-wrap">
    <div v-if="toast" class="demo-toast">{{ toast }}</div>
    <div class="demo-hero">
      <div class="demo-hero-main">
        <div class="demo-kicker">全流程测试 · 500 件样本池</div>
        <h2>从卸车到发运，完整跑一遍</h2>
        <div class="sub" style="margin:4px 0 0">独立测试区，不影响正式工作台；复核和分拣都在弹窗里操作。</div>
        <div class="demo-hero-stats">
          <div><b>500</b><span>样本池</span></div>
          <div><b>{{ cfg.samples }}</b><span>本批件数</span></div>
          <div><b>{{ percent }}%</b><span>当前进度</span></div>
        </div>
      </div>

      <div class="demo-hero-center">
        <div class="demo-center-label">测试控制台</div>
        <button class="btn primary demo-start-btn" :disabled="busy" @click="start">{{ busy ? '测试中…' : '开始测试' }}</button>
        <div class="row demo-hero-actions">
          <button class="btn" @click="openSettings">参数设置</button>
          <button class="btn" @click="clearDemo">清空测试数据</button>
          <button class="btn" @click="reset">重置</button>
        </div>
        <button class="btn" style="width:100%" @click="openSim3d">3D 流程仿真</button>
        <div class="demo-center-hint">当前批次 {{ cfg.samples }} 件 · 预计 6 个阶段</div>
      </div>

      <div class="demo-hero-side">
        <b style="font-size:13px;color:#0f172a">注意事项</b>
        <div class="demo-note-row"><span class="demo-note-dot"></span>测试数据使用测试编号前缀，不混入正式统计。</div>
        <div class="demo-note-row"><span class="demo-note-dot"></span>复核、分拣都在弹窗里完成，可一键也可手动。</div>
        <div class="demo-note-row"><span class="demo-note-dot"></span>参数只影响本页测试，不会改动生产配置。</div>
        <div class="demo-note-row"><span class="demo-note-dot"></span>3D 流程仿真点右侧按钮，在独立页面打开，只读演示不写库。</div>
      </div>
    </div>

    <div class="demo-progress-card">
      <div class="row">
        <b>全流程进度</b>
        <span class="tag">{{ stage >= 0 ? stages[stage] : '未开始' }}</span>
        <span class="demo-pct">{{ percent }}%</span>
      </div>
      <div class="demo-bar"><div :style="{width: percent + '%'}"></div></div>
      <div class="demo-stages">
        <div v-for="(s, i) in stages" :key="s" @click="clickStage(i)"
             :class="['demo-stage', 'clickable', {on: i <= stage, active: i === stage}]">
          <span class="demo-dot">{{ i + 1 }}</span>
          <b>{{ s }}</b>
        </div>
      </div>
      <div class="demo-status">{{ statusText }}</div>
      <div class="row" style="margin-top:10px;flex-wrap:wrap">
        <button v-if="stage === 2" class="btn primary" @click="openReview">打开复核弹窗</button>
        <button v-if="stage === 3 && !bagNo" class="btn primary" @click="openSort">打开分拣弹窗</button>
        <button v-if="stage === 4 && !inboundConfirmed" class="btn primary" @click="showInbound = true">核对入库单</button>
        <button v-if="stage === 4 && inboundConfirmed && !outboundConfirmed" class="btn primary" @click="showOutbound = true">核对出库单</button>
        <button v-if="stage === 5" class="btn primary" @click="showShip = true">发运打印</button>
        <span class="sub" style="margin:0">当前样本 {{ total }} 件 · 已复核 {{ reviewed }} · 已分拣 {{ sorted }}</span>
      </div>
    </div>

    <div class="demo-grid">
      <div class="panel">
        <div class="row"><b>过程记录</b><span class="sub" style="margin:0">每一步都在这里留一条</span></div>
        <div class="demo-timeline">
          <div v-for="(e, i) in events" :key="i" class="demo-event">
            <span class="demo-event-dot"></span>
            <span class="demo-event-time">{{ e.t }}</span>
            <span>{{ e.text }}</span>
          </div>
          <div v-if="!events.length" class="sub" style="padding:12px">还没有开始，点右上角“开始测试”。</div>
        </div>
        <div class="demo-board">
          <div><span>待复核</span><b>{{ reviewRows.length }}</b></div>
          <div><span>待分拣</span><b>{{ sortRows.length }}</b></div>
          <div><span>当前袋</span><b>{{ bagNo || '-' }}</b></div>
          <div><span>过程事件</span><b>{{ events.length }}</b></div>
        </div>
        <div class="demo-batch-wrap">
          <div class="row" style="margin-bottom:8px">
            <b>本批明细</b>
            <span class="sub" style="margin:0">共 {{ batchRows.length }} 件 · 缩略图可放大</span>
            <span class="sub" style="margin-left:auto;margin:0">复核 {{ reviewed }} · 分拣 {{ sorted }}</span>
          </div>
          <table v-if="batchRows.length">
            <thead><tr><th style="width:58px">面单</th><th>运单号</th><th>段码</th><th>收件人</th><th>状态</th></tr></thead>
            <tbody>
              <tr v-for="b in batchRows" :key="b.scan_id">
                <td><img v-if="b.image_path" :src="imgUrl(b.image_path)" class="demo-thumb" style="width:40px;height:40px;cursor:zoom-in" @click="showImage = b.image_path"></td>
                <td><b>{{ b.biz_no }}</b></td>
                <td>{{ b.segment || '-' }}</td>
                <td>{{ b.receiver || '-' }}</td>
                <td><span class="tag">{{ statusCn[b.status] || b.status }}</span></td>
              </tr>
            </tbody>
          </table>
          <div v-else class="sub" style="text-align:center;padding:20px">开始测试后，本批明细显示在这里</div>
        </div>
      </div>
      <div class="panel demo-metrics">
        <div class="row"><b>本批数据</b><span class="sub" style="margin:0">按实际处理结果统计</span></div>
        <div class="demo-metric-grid">
          <div class="demo-metric"><span>自动放行率</span><b>{{ autoRate }}%</b></div>
          <div class="demo-metric"><span>需复核率</span><b>{{ reviewRate }}%</b></div>
          <div class="demo-metric"><span>自动放行件数</span><b>{{ autoPassed }}</b></div>
          <div class="demo-metric"><span>需复核件数</span><b>{{ reviewInitial }}</b></div>
        </div>
        <div class="demo-mini"><span>样本总数</span><b>{{ total }}</b></div>
        <div class="demo-mini"><span>已复核</span><b>{{ reviewed }}</b></div>
        <div class="demo-mini"><span>已分拣</span><b>{{ sorted }}</b></div>
        <div class="demo-chart">
          <div class="row"><b style="font-size:12px">复核完成度</b><span style="margin-left:auto;font-size:11px;color:#94a3b8">实时</span></div>
          <div class="demo-donut">
            <svg viewBox="0 0 120 120" style="width:112px;height:112px">
              <circle cx="60" cy="60" r="46" fill="none" stroke="#e8f1fb" stroke-width="12"></circle>
              <circle cx="60" cy="60" r="46" fill="none" stroke="url(#donutGrad)" stroke-width="12"
                      stroke-linecap="round" :stroke-dasharray="(passRate * 2.89) + ' 999'"
                      transform="rotate(-90 60 60)"></circle>
              <defs><linearGradient id="donutGrad" x1="0" y1="0" x2="1" y2="1">
                <stop offset="0" stop-color="#06b6d4"/><stop offset="1" stop-color="#0ea5e9"/>
              </linearGradient></defs>
              <text x="60" y="58" text-anchor="middle" font-size="22" font-weight="700" fill="#0f172a">{{ passRate }}%</text>
              <text x="60" y="74" text-anchor="middle" font-size="10" fill="#94a3b8">已复核</text>
            </svg>
            <div class="demo-donut-legend">
              <div><span class="demo-dot-blue"></span>已复核 <b>{{ reviewed }}</b></div>
              <div><span class="demo-dot-gray"></span>待复核 <b>{{ reviewRows.length }}</b></div>
              <div><span class="demo-dot-gray"></span>已分拣 <b>{{ sorted }}</b></div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div class="panel demo-field" style="margin-top:16px">
      <div class="row">
        <b>现场信息</b>
        <span class="sub" style="margin:0">生产实时格口，仅供测试参照；打印表单按当前批次</span>
        <button class="btn" style="margin-left:auto;padding:5px 12px;font-size:12px" @click="loadField">刷新</button>
      </div>
      <div class="demo-field-body">
        <div class="demo-chute-grid">
          <div v-for="c in chutes" :key="c.code" class="demo-chute" @click="openChute(c)" style="cursor:pointer">
            <div class="row" style="margin:0">
              <b>格口 {{ c.code }}</b>
              <span class="sub" style="margin:0">{{ c.zone }}</span>
              <span class="sub" style="margin-left:auto;margin:0">{{ c.pct }}%</span>
            </div>
            <div class="demo-chute-bar"><div :style="{width: Math.min(100, c.pct) + '%', background: chuteColor(c.level)}"></div></div>
            <div class="sub" style="margin:4px 0 0">{{ c.current }} / {{ c.capacity }} 件 · {{ c.level }}</div>
          </div>
          <div v-if="!chutes.length" class="sub" style="padding:16px">暂无格口数据</div>
        </div>
      </div>
    </div>

    <div class="panel shelf-panel" style="margin-top:16px">
      <div class="row">
        <b style="cursor:pointer" @click="showStorageHelp = true">暂存位 · {{ storageMode === "bag" ? "入区袋暂存位" : "复核 / 异常件暂存位" }}</b>
        <span class="sub" style="margin:0">自动放行件不占暂存位，直接进分拣</span>
        <button class="btn" style="padding:4px 10px;font-size:12px" @click="showStorageHelp = true">说明</button>
        <span class="tag" :style="shelfUsage.pct >= 80 ? 'background:#fef2f2;color:#b91c1c' : 'background:#eff6ff;color:#1d4ed8'">{{ shelfUsage.used }} / {{ shelfUsage.total }} 占用</span>
        <span v-if="shelfUsage.pct >= 80" class="tag" style="background:#fef2f2;color:#b91c1c">暂存区将满</span>
        <button class="btn" style="margin-left:auto;padding:5px 12px;font-size:12px" @click="loadShelves">刷新</button>
      </div>
      <div class="shelf-zone-tabs">
        <span class="filter" :class="{on: storageMode === 'parcel'}" @click="setStorage('parcel')">复核 / 异常暂存</span>
        <span class="filter" :class="{on: storageMode === 'bag'}" @click="setStorage('bag')">入区暂存位</span>
      </div>
      <div class="shelf-zone-tabs">
        <span v-for="z in shelfZones" :key="z" class="filter" :class="{on: shelfZone === z}" @click="shelfZone = z">{{ z }}</span>
      </div>
      <div class="sub" style="margin:8px 0 0">
        {{ storageMode === "bag" ? "用途：已封包、待发运的袋；编号 B-区-R排-位" : "用途：复核/异常件短时缓冲；编号 区-R排-位" }}
        · 8 个区 × 3 个货架 × 12 个货位 = 288 个位置
        · 点标题或“说明”看完整规则
      </div>
      <div class="shelf-racks">
        <div v-for="r in shelfRacks" :key="r.zone + r.rack" class="shelf-rack">
          <div class="shelf-head"><b>{{ r.zone }} {{ r.rack }}</b><span>{{ r.used }} / {{ r.total }} 个位置已占用</span></div>
          <div class="shelf-slots">
            <span v-for="s in r.slots" :key="s.code" :class="['shelf-slot', {on: s.used}]" :title="s.code + (s.used ? ' · 已占用' : ' · 空闲')">{{ s.no }}</span>
          </div>
        </div>
        <div v-if="!shelfRacks.length" class="sub" style="padding:16px">这个区还没有货架数据</div>
      </div>
    </div>

    <div v-if="showArrival" class="demo-mask" @click.self="showArrival = false">
      <div class="demo-modal" style="width:620px">
        <div class="row"><b>到车核对 · 随车单</b><span class="tag">{{ arrivalConfirmed ? "已核对" : "待核对" }}</span>
          <button class="demo-x" style="margin-left:auto" @click="showArrival = false">关闭</button></div>
        <div style="margin-top:12px;display:flex;gap:10px;align-items:flex-start">
          <a href="/static/samples/trip_note_01.jpg" target="_blank" style="flex:0 0 150px">
            <img src="/static/samples/trip_note_01.jpg" style="width:150px;height:100px;object-fit:cover;border-radius:8px;border:1px solid #e2e8f0">
          </a>
          <div class="sub" style="margin:0">实体随车单原件：点图可看大图，核对封签和件数后再卸车。</div>
        </div>
        <div class="stage-flow" style="margin-top:12px">
          <span class="stage-flow-node">司机交随车单</span><span class="stage-flow-arrow">→</span>
          <span class="stage-flow-node">核对封签 / 件数</span><span class="stage-flow-arrow">→</span>
          <span class="stage-flow-node">卸车清点</span><span class="stage-flow-arrow">→</span>
          <span class="stage-flow-node">识别后生成入库单</span>
        </div>
        <div class="doc-check-table">
          <div><span>随车单号</span><b>{{ docs[2].no }}</b></div>
          <div><span>上游网点</span><b>成都转运中心</b></div>
          <div><span>车牌 / 司机</span><b>川A12345 / 李建国</b></div>
          <div><span>封签号</span><b>FJ-20261204-001</b></div>
          <div><span>交接件数</span><b>{{ total || cfg.samples }} 件</b></div>
          <div><span>单据性质</span><b>上游随车交接单</b></div>
        </div>
        <div class="stage-msg" style="margin-top:12px"><b>说明</b> 随车单由网点司机带来，只核对封签、车牌、件数；入库单要等识别出每件运单号后，系统再生成。</div>
        <div class="row" style="margin-top:14px">
          <button class="btn" @click="printDoc(docs[2])">打印随车单</button>
          <button class="btn primary" style="margin-left:auto" @click="confirmArrival">核对完成，卸车</button>
        </div>
      </div>
    </div>

    <div v-if="showBagLabel" class="demo-mask" @click.self="showBagLabel = false">
      <div class="demo-modal" style="width:560px">
        <div class="row"><b>集包完成 · 打印袋牌</b><button class="demo-x" style="margin-left:auto" @click="showBagLabel = false">关闭</button></div>
        <div class="doc-check-table" style="grid-template-columns:1fr 1fr">
          <div><span>袋号</span><b>{{ bagNo || "-" }}</b></div>
          <div><span>件数</span><b>{{ sorted }} 件</b></div>
        </div>
        <div class="stage-msg" style="margin-top:12px"><b>下一步</b> 袋牌贴到袋上后，再核对入库单；不要等到发运才打印。</div>
        <div class="row" style="margin-top:14px">
          <a v-if="bagNo" class="btn" :href="'/api/bags/' + bagNo + '/label'" target="_blank">打印袋牌</a>
          <button class="btn primary" style="margin-left:auto" @click="showBagLabel = false; showInbound = true">下一步：核对入库单</button>
        </div>
      </div>
    </div>

    <div v-if="showInbound" class="demo-mask" @click.self="showInbound = false">
      <div class="demo-modal" style="width:680px">
        <div class="row"><b>入库单 · 识别后生成</b><span class="tag">{{ inboundConfirmed ? "已核对" : "待核对" }}</span>
          <button class="demo-x" style="margin-left:auto" @click="showInbound = false">关闭</button></div>
        <div class="doc-check-table">
          <div><span>入库单号</span><b>{{ docs[0].no }}</b></div>
          <div><span>随车单号</span><b>{{ docs[2].no }}</b></div>
          <div><span>识别件数</span><b>{{ total }} 件</b></div>
          <div><span>本批件数</span><b>{{ batchRows.length || total }} 件</b></div>
          <div><span>生成时间</span><b>{{ todayStr }}</b></div>
          <div><span>来源</span><b>系统按识别运单汇总</b></div>
        </div>
        <div class="stage-msg" style="margin-top:12px;background:#f0f9ff;border-color:#bae6fd;color:#0369a1">
          <b>运单预览</b>
          <span v-for="r in batchRows.slice(0, 5)" :key="r.scan_id" style="display:inline-block;margin:4px 6px 0 0;padding:3px 8px;border-radius:6px;background:#fff;border:1px solid #bae6fd">{{ r.biz_no }}</span>
          <span v-if="batchRows.length > 5" style="color:#64748b">等 {{ batchRows.length }} 件</span>
        </div>
        <div class="stage-msg" style="margin-top:12px"><b>说明</b> 入库单不是司机带来的，是识别出运单号和段码后系统生成的；核对件数和运单后再进入复核。</div>
        <div class="row" style="margin-top:14px">
          <button class="btn" @click="printDoc(docs[0])">打印入库单</button>
          <button class="btn primary" style="margin-left:auto" @click="confirmInbound">核对入库单，进入复核</button>
        </div>
      </div>
    </div>

    <div v-if="showOutbound" class="demo-mask" @click.self="showOutbound = false">
      <div class="demo-modal" style="width:620px">
        <div class="row"><b>出库单核对</b><span class="tag">{{ outboundConfirmed ? "已核对" : "待核对" }}</span>
          <button class="demo-x" style="margin-left:auto" @click="showOutbound = false">关闭</button></div>
        <div class="doc-check-table">
          <div><span>单据编号</span><b>{{ docs[1].no }}</b></div>
          <div><span>日期</span><b>{{ todayStr }}</b></div>
          <div><span>袋号</span><b>{{ bagNo || "-" }}</b></div>
          <div><span>件数</span><b>{{ sorted }} 件</b></div>
          <div><span>线路</span><b>西南 / 华东</b></div>
          <div><span>状态</span><b>测试模式模拟单据</b></div>
        </div>
        <div class="stage-msg" style="margin-top:12px"><b>核对要求</b> 袋号、件数、线路与出库单一致；核对后进入发运，并打印随车单交司机。</div>
        <div class="row" style="margin-top:14px">
          <button class="btn" @click="printDoc(docs[1])">打印出库单</button>
          <button class="btn primary" style="margin-left:auto" @click="confirmOutbound">确认出库单，进入发运</button>
        </div>
      </div>
    </div>

    <div v-if="showStorageHelp" class="demo-mask" @click.self="showStorageHelp = false">
      <div class="demo-modal" style="width:760px">
        <div class="row"><b>暂存位说明</b><button class="demo-x" style="margin-left:auto" @click="showStorageHelp = false">关闭</button></div>
        <div class="storage-help-grid">
          <div class="storage-help-block">
            <div class="kicker">A · 复核 / 异常件暂存位</div>
            <b>用途</b>
            <p>复核通过后需要短暂停留、或异常件等待人工处理的包裹，才放这里。自动放行件不占位，直接进分拣。</p>
            <b>编号</b>
            <div class="help-code">区号 - R排 - 两位位号</div>
            <div class="help-code">XN-R1-03</div>
            <b>排布</b>
            <p>8 个区 × 3 个货架（R1~R3）× 12 个货位（01~12），共 288 个位置，每格 1 件。</p>
          </div>
          <div class="storage-help-block">
            <div class="kicker">B · 入区袋暂存位</div>
            <b>用途</b>
            <p>包裹封包后、等待发运的袋，放这里；和包裹暂存位分开，避免袋和件抢位。</p>
            <b>编号</b>
            <div class="help-code">B - 区号 - R排 - 两位位号</div>
            <div class="help-code">B-XN-R1-03</div>
            <b>排布</b>
            <p>同样是 8 个区 × 3 个货架 × 12 个货位，共 288 个位置，每格 1 个袋。</p>
          </div>
        </div>
        <div class="storage-help-zones">
          <b>区号对照</b>
          <span>XN 西南</span><span>HD 华东</span><span>HN 华南</span><span>HB 华北</span>
          <span>HZ 华中</span><span>DB 东北</span><span>XB 西北</span><span>00 待定</span>
        </div>
        <div class="stage-msg" style="margin-top:12px"><b>为什么分两套</b> 包裹和袋的生命周期不同，分表、分前缀，互不抢占；暂存位是短时缓冲，不是长期库存。</div>
      </div>
    </div>

    <div v-if="showStageDetail" class="demo-mask" @click.self="showStageDetail = false">
      <div class="demo-modal" style="width:860px">
        <div class="row">
          <b style="font-size:17px">{{ stageDetail.title }}</b>
          <span class="tag">{{ stageDetail.sub }}</span>
          <button class="demo-x" style="margin-left:auto" @click="showStageDetail = false">关闭</button>
        </div>
        <div class="stage-flow">
          <template v-for="(f, i) in (stageDetail.flow || [])" :key="f">
            <span class="stage-flow-node">{{ f }}</span>
            <span v-if="i < (stageDetail.flow || []).length - 1" class="stage-flow-arrow">→</span>
          </template>
        </div>
        <div class="stage-grid" style="margin-top:14px">
          <div class="stage-block">
            <b>这一步要做什么</b>
            <div v-for="r in (stageDetail.req || [])" :key="r" class="stage-li">· {{ r }}</div>
          </div>
          <div class="stage-block">
            <b>进入条件</b>
            <div class="stage-entry">{{ stageDetail.entry }}</div>
            <b style="display:block;margin-top:12px">通过后去哪</b>
            <div class="stage-exit">{{ stageDetail.exit }}</div>
          </div>
        </div>
        <div v-if="stageDetail.docs" class="stage-docs">
          <div class="row"><b>到车单据</b><span class="sub" style="margin:0">共 1 份：随车单；点击查看电子版，入库单在识别后生成</span></div>
          <div class="stage-doc-grid">
            <div v-for="d in unloadDocs" :key="d.kind" class="stage-doc" @click="openDoc(d)" style="cursor:pointer">
              <div class="row"><b>{{ d.kind }}</b><span class="sub" style="margin:0">{{ d.no }}</span></div>
              <div class="sub">{{ d.qty }} 件 · {{ d.route }}</div>
              <div class="sub" style="margin-top:4px;color:#1d4ed8">点击查看并核对</div>
              <button class="btn" style="margin-top:8px" @click.stop="printDoc(d)">打印{{ d.kind }}</button>
            </div>
          </div>
        </div>
        <div class="stage-msg"><b>消息去向</b> {{ stageDetail.msg }}</div>
        <div class="row" style="margin-top:14px">
          <span class="sub" style="margin:0" v-if="stageDetailIdx < stage">该环节已完成，仅查看详情；需要重跑请先点“重置”。</span>
          <span class="sub" style="margin:0" v-else-if="stageDetailIdx > stage">尚未到达这个环节，请按顺序完成前一步。</span>
          <span class="sub" style="margin:0" v-else>测试模式只推进页面流程，不发送真实站内消息</span>
          <button v-if="stageDetailIdx === stage" class="btn primary" style="margin-left:auto" @click="runStageAction">{{ stageDetailIdx === 0 && !arrivalConfirmed ? '先核对随车单' : stageDetail.action }}</button>
        </div>
      </div>
    </div>

    <div v-if="showChute && selectedChute" class="demo-mask" @click.self="showChute = false">
      <div class="demo-modal" style="width:520px">
        <div class="row"><b>格口 {{ selectedChute.code }} · {{ selectedChute.zone }}</b>
          <span class="tag">{{ selectedChute.level }}</span>
          <button class="demo-x" style="margin-left:auto" @click="showChute = false">关闭</button>
        </div>
        <div class="chute-detail-main">
          <div class="chute-num">{{ selectedChute.current }}<span>/ {{ selectedChute.capacity }} 件</span></div>
          <div class="demo-bar" style="margin-top:10px"><div :style="{width: Math.min(100, selectedChute.pct) + '%', background: chuteColor(selectedChute.level)}"></div></div>
          <div class="chute-stats">
            <div><span>水位</span><b>{{ selectedChute.pct }}%</b></div>
            <div><span>本小时</span><b>{{ selectedChute.pph }} 件</b></div>
            <div><span>今日</span><b>{{ selectedChute.today }} 件</b></div>
            <div><span>装满预计</span><b>{{ selectedChute.eta_minutes == null ? '-' : selectedChute.eta_minutes + ' 分钟' }}</b></div>
          </div>
          <div class="stage-msg" style="margin-top:12px"><b>建议</b> {{ chuteAdvice(selectedChute) }}</div>
        </div>
      </div>
    </div>

    <div v-if="showStageInfo" class="demo-mask" @click.self="showStageInfo = false">
      <div class="demo-modal" style="width:520px">
        <div class="row"><b>{{ stageInfoTitle }}</b><button class="demo-x" style="margin-left:auto" @click="showStageInfo = false">关闭</button></div>
        <div class="demo-tip" style="margin-top:12px">{{ stageInfoText }}</div>
      </div>
    </div>

    <div v-if="showShip" class="demo-mask" @click.self="showShip = false">
      <div class="demo-modal" style="width:620px">
        <div class="row"><b>发运与打印</b><button class="demo-x" style="margin-left:auto" @click="showShip = false">关闭</button></div>
        <div class="demo-ship-grid" style="margin-top:14px">
          <div><span>当前袋号</span><b>{{ bagNo || '尚未集包' }}</b></div>
          <div><span>已分拣</span><b>{{ sorted }} 件</b></div>
          <div><span>格口</span><b>{{ chutes.length }} 个</b></div>
        </div>
        <div class="demo-print" style="margin-top:14px">
          <b style="font-size:13px">发运单据</b>
          <button class="btn" @click="printDoc(docs[2])">打印随车单</button>
        </div>
        <div class="sub" style="margin-top:10px">发运前确认：出库单已核对、袋牌已贴、装车清单和随车单已打印，司机随车带走。</div>
        <div class="row" style="margin-top:14px">
          <button class="demo-x" @click="showShip = false">稍后处理</button>
          <button class="btn primary" style="margin-left:auto" @click="finishShip">确认发运，随车单交司机</button>
        </div>
      </div>
    </div>

    <div v-if="showSettings" class="demo-mask" @click.self="showSettings = false">
      <div class="demo-modal" style="width:520px">
        <div class="row"><b>测试参数</b><button class="demo-x" @click="showSettings = false">关闭</button></div>
        <div class="demo-form">
          <label><span>样本数</span><input type="number" v-model.number="cfg.samples" min="1" max="500"></label>
          <label><span>卸车耗时（秒）</span><input type="number" v-model.number="cfg.unload" min="0" max="30"></label>
          <label><span>识别耗时（秒）</span><input type="number" v-model.number="cfg.detect" min="0" max="60"></label>
          <label><span>复核节奏（秒/件）</span><input type="number" v-model.number="cfg.review" min="0" max="10" step="0.1"></label>
          <label><span>分拣节奏（秒/件）</span><input type="number" v-model.number="cfg.sort" min="0" max="10" step="0.1"></label>
        </div>
        <div class="row" style="margin-top:18px">
          <button class="btn" @click="fillDefaults">一键填充</button>
          <button class="btn primary" style="margin-left:auto" @click="showSettings = false">保存</button>
        </div>
      </div>
    </div>

    <div v-if="showReview" class="demo-mask" @click.self="showReview = false">
      <div class="demo-modal" style="width:1040px">
        <div class="demo-modal-head">
          <div>
            <b>复核台 · 测试</b>
            <span class="sub" style="margin-left:8px">点左边任意一件，右边看原图、识别结果并处理</span>
            <div class="sub" style="margin:6px 0 0">本批共 {{ total }} 件 · 自动放行 {{ autoPassed }} 件 · 需复核 {{ reviewInitial }} 件 · 当前待复核 {{ reviewRows.length }} 件</div>
            <div class="demo-head-meta">
              <span><b>{{ reviewRows.length }}</b> 待复核</span>
              <span><b>{{ reviewed }}</b> 已复核</span>
              <span><b>{{ sorted }}</b> 已分拣</span>
            </div>
          </div>
          <div class="demo-ai">
            <div class="row"><b>本批分析</b><span class="tag">实时</span></div>
            <div class="demo-ai-score">{{ autoRate }}<span>%</span></div>
            <div class="demo-ai-text">{{ agentText }}</div>
          </div>
          <button class="demo-x" @click="showReview = false">关闭</button>
        </div>
        <div class="demo-review">
          <div class="demo-queue">
            <div v-for="r in reviewRows" :key="r.scan_id" @click="sel = r"
                 :class="['demo-queue-item', {on: sel && sel.scan_id === r.scan_id}]">
              <img v-if="r.image_path" :src="imgUrl(r.image_path)" class="demo-thumb">
              <div v-else class="demo-thumb demo-thumb-empty">无图</div>
              <div class="demo-queue-info">
                <b>{{ r.biz_no }}</b>
                <span>{{ r.segment || '-' }}</span>
                <span>{{ r.receiver || '-' }}</span>
              </div>
            </div>
            <div v-if="!reviewRows.length" class="sub" style="padding:16px;text-align:center">待复核已清空</div>
          </div>
          <div class="demo-detail" v-if="sel">
            <div class="demo-detail-head">
              <div><b>{{ sel.biz_no }}</b><span class="tag" style="margin-left:8px">待复核</span></div>
              <span class="sub">{{ sel.created_at || '' }}</span>
            </div>
            <div class="demo-detail-body">
              <div class="demo-photo">
                <img v-if="sel.image_path" :src="imgUrl(sel.image_path)" alt="面单原图" style="cursor:zoom-in" @click="showImage = sel.image_path">
                <div v-else class="demo-thumb-empty" style="height:220px;display:grid;place-items:center">测试件暂无原图</div>
                <div class="demo-photo-cap">面单原图 · 测试样本</div>
              </div>
              <div class="demo-detail-main">
                <div class="demo-detail-grid">
                  <div><span>段码</span><input v-if="editing" v-model="draft.segment" class="demo-input"><b v-else>{{ sel.segment || '-' }}</b></div>
                  <div><span>收件人</span><input v-if="editing" v-model="draft.receiver" class="demo-input"><b v-else>{{ sel.receiver || '-' }}</b></div>
                  <div><span>电话</span><input v-if="editing" v-model="draft.phone" class="demo-input"><b v-else>{{ sel.phone || '-' }}</b></div>
                  <div><span>承运商</span><input v-if="editing" v-model="draft.carrier" class="demo-input"><b v-else>{{ sel.carrier || '-' }}</b></div>
                  <div><span>重量</span><b>{{ sel.weight_kg == null ? '-' : sel.weight_kg + ' kg' }}</b></div>
                  <div><span>状态</span><b>待人工确认</b></div>
                </div>
                <div class="demo-note">识别结果完整，建议通过上架；通过后自动分配暂存位。</div>
                <div class="row" style="margin-top:14px;flex-wrap:wrap">
                  <button class="btn" @click="reject(sel)">驳回</button>
                  <button v-if="!editing" class="btn" @click="startEdit">修改识别字段</button>
                  <button v-else class="btn primary" @click="saveEdit">保存修改</button>
                  <button v-if="editing" class="btn" @click="editing = false">取消</button>
                  <button class="btn primary" style="margin-left:auto" @click="approve(sel)">通过上架</button>
                </div>
              </div>
            </div>
          </div>
          <div v-else class="demo-detail demo-empty">左边选一件查看详情</div>
        </div>
        <div class="row" style="margin-top:14px">
          <span class="sub" style="margin:0">剩余 {{ reviewRows.length }} 件</span>
          <button class="btn primary" style="margin-left:auto" :disabled="busy || !reviewRows.length" @click="approveAll">一键复核全部</button>
        </div>
      </div>
    </div>

    <div v-if="showSort" class="demo-mask" @click.self="showSort = false">
      <div class="demo-modal" style="width:960px">
        <div class="demo-modal-head">
          <div><b>分拣集包 · 测试</b><span class="sub" style="margin-left:8px">落格 → 集包 → 封包 → 入区</span></div>
          <div class="demo-ai">
            <div class="row"><b>本批分析</b><span class="tag">实时</span></div>
            <div class="demo-ai-score">{{ autoRate }}<span>%</span></div>
            <div class="demo-ai-text">{{ agentText }}</div>
          </div>
          <button class="demo-x" @click="showSort = false">关闭</button>
        </div>
        <div class="demo-sort-top">
          <div><span>待分拣</span><b>{{ sortRows.length }}</b></div>
          <div><span>已落格</span><b>{{ sortDone }}</b></div>
          <div><span>集包</span><b>{{ bagNo || '等待' }}</b></div>
        </div>
        <div class="shelf-zone-tabs" style="margin-top:10px">
          <span class="filter" :class="{on: sortSource === 'all'}" @click="sortSource = 'all'; sortPage = 1">全部 {{ sortRows.length }}</span>
          <span class="filter" :class="{on: sortSource === 'auto'}" @click="sortSource = 'auto'; sortPage = 1">自动放行 {{ sortAutoCount }}</span>
          <span class="filter" :class="{on: sortSource === 'review'}" @click="sortSource = 'review'; sortPage = 1">复核通过 {{ sortReviewCount }}</span>
        </div>
        <div class="sort-basis">
          <b>分拣依据</b> 段码前 3 位 → 路线编号 → 大区 → 格口；每件下方显示系统建议，可手动改格口。
        </div>
        <div class="demo-bar" style="margin-top:14px"><div :style="{width: sortPercent + '%'}"></div></div>
        <div class="demo-sort-list" style="max-height:52vh">
          <div class="sub" style="padding:0 12px 6px">共 {{ sortViewRows.length }} 件 · 第 {{ sortPage }} / {{ sortPageCount }} 页 · 每页 {{ sortPageSize }} 件</div>
          <div v-for="r in sortPageRows" :key="r.scan_id" class="demo-sort-item" style="flex-wrap:wrap">
            <img v-if="r.image_path" :src="imgUrl(r.image_path)" class="demo-thumb" style="width:44px;height:44px;cursor:zoom-in" @click="showImage = r.image_path">
            <b>{{ r.biz_no }}</b><span>{{ r.segment || '-' }}</span>
            <span class="tag" style="background:#eff6ff;color:#1d4ed8">{{ r.confirmed_at ? "复核通过" : "自动放行" }}</span>
            <span class="sort-suggest">建议 {{ suggestFor(r).zone }} · 格口 {{ suggestFor(r).chute || '自动' }}</span>
            <select v-model="pickedChute[r.scan_id]" class="sort-select">
              <option value="">自动</option>
              <option v-for="c in chuteOptionsFor(r)" :key="c.code" :value="c.code">{{ c.code }} · {{ c.zone }} · {{ c.route_name }}</option>
            </select>
            <button class="btn" style="padding:4px 10px;font-size:12px" :disabled="busy" @click="sortOne(r)">手动落格</button>
          </div>
          <div v-if="!sortViewRows.length" class="sub" style="padding:16px;text-align:center">当前分类没有待分拣件</div>
        </div>
        <div class="row" style="margin-top:8px;justify-content:center">
          <button class="btn" :disabled="sortPage <= 1" @click="sortPage = Math.max(1, sortPage - 1)">上一页</button>
          <span class="sub" style="margin:0">第 {{ sortPage }} / {{ sortPageCount }} 页</span>
          <button class="btn" :disabled="sortPage >= sortPageCount" @click="sortPage = Math.min(sortPageCount, sortPage + 1)">下一页</button>
        </div>
        <div class="row" style="margin-top:14px">
          <span class="sub" style="margin:0">{{ sortHint }}</span>
          <button class="btn primary" style="margin-left:auto" :disabled="busy || !sortViewRows.length" @click="sortAll">{{ sortDone >= sortViewRows.length && sortViewRows.length ? '完成集包' : (sortDone ? '继续一键分拣' : '一键分拣') }}</button>
        </div>
      </div>
    </div>

    <div v-if="showImage" class="demo-mask" @click.self="showImage = ''" style="z-index:150;background:rgba(2,6,23,.82)">
      <img :src="imgUrl(showImage)" style="max-width:92vw;max-height:90vh;border-radius:10px;box-shadow:0 20px 60px rgba(0,0,0,.4)">
    </div>

    <div v-if="showDone" class="demo-mask" @click.self="showDone = false">
      <div class="demo-modal" style="width:520px;text-align:center">
        <div class="demo-done-mark">✓</div>
        <h2 style="margin:10px 0 4px">全流程测试完成</h2>
        <div class="sub">卸车 → 识别 → 复核 → 分拣 → 集包 → 发运</div>
        <div class="demo-done-grid">
          <div><span>样本</span><b>{{ total }}</b></div>
          <div><span>复核</span><b>{{ reviewed }}</b></div>
          <div><span>分拣</span><b>{{ sorted }}</b></div>
          <div><span>集包</span><b>{{ bagNo || '-' }}</b></div>
        </div>
        <div class="row" style="justify-content:center;margin-top:16px">
          <button class="btn" @click="showDone = false">关闭</button>
          <button class="btn primary" @click="showDone = false; reset()">再测试一次</button>
        </div>
      </div>
    </div>
  </div>`,
  setup() {
    const stages = ["卸车", "识别", "复核", "分拣", "集包", "发运"];
    const stage = ref(-1);
    const percent = ref(0);
    const busy = ref(false);
    const total = ref(0);
    const reviewed = ref(0);
    const sorted = ref(0);
    const rejected = ref(0);
    const reviewRows = ref([]);
    const sortRows = ref([]);
    const sortSource = ref("all");
    const sortAutoCount = computed(() => sortRows.value.filter(r => !r.confirmed_at).length);
    const sortReviewCount = computed(() => sortRows.value.filter(r => !!r.confirmed_at).length);
    const sortViewRows = computed(() => sortRows.value.filter(r =>
      sortSource.value === "all" || (sortSource.value === "auto" ? !r.confirmed_at : !!r.confirmed_at)));
    const sortPage = ref(1);
    const sortPageSize = 10;
    const sortPageCount = computed(() => Math.max(1, Math.ceil(sortViewRows.value.length / sortPageSize)));
    const sortPageRows = computed(() => {
      const p = Math.min(Math.max(1, sortPage.value), sortPageCount.value);
      return sortViewRows.value.slice((p - 1) * sortPageSize, p * sortPageSize);
    });
    const sortDone = ref(0);
    const sortPercent = ref(0);
    const sortHint = ref("点开始后逐件落格，再自动集包封包");
    const bagNo = ref("");
    const sel = ref(null);
    const showSettings = ref(false);
    const showReview = ref(false);
    const showSort = ref(false);
    const showDone = ref(false);
    const showStageInfo = ref(false);
    const showShip = ref(false);
    const stageInfoTitle = ref("");
    const stageInfoText = ref("");
    const chutes = ref([]);
    const chuteList = ref([]);
    const segMap = ref([]);
    const pickedChute = ref({});
    const shelves = ref([]);
    const shelfZone = ref("全部");
    const storageMode = ref("parcel");
    const showStorageHelp = ref(false);
    const toast = ref("");
    let toastTimer = null;
    const showArrival = ref(false);
    const arrivalConfirmed = ref(false);
    const showInbound = ref(false);
    const inboundConfirmed = ref(false);
    const showOutbound = ref(false);
    const outboundConfirmed = ref(false);
    const showBagLabel = ref(false);
    const selectedChute = ref(null);
    const showChute = ref(false);
    const showStageDetail = ref(false);
    const stageDetailIdx = ref(-1);
    const statusCn = { pending_review: "待复核", stored: "已暂存待分拣", sorted: "已落格", bagged: "已集包", staged: "已入区", shipped: "已发运", rejected: "已退回重拍" };
    const todayStr = new Date().toISOString().slice(0, 10);
    const manifestPrintUrl = "/manifest-print?plate=" + encodeURIComponent("川A12345") + "&date=" + todayStr;
    const stageDetails = [
      { title: "卸车", sub: "到车收货 / 核对单据", req: ["司机交随车交接单", "核对封签、车牌、件数", "卸车清点", "识别后系统生成入库单"], entry: "车辆到库，随车单和封签齐全", exit: "件数一致进入识别；识别后核对入库单", flow: ["车辆到库", "核对单据", "清点件数", "拍照入场"], msg: "随车单由司机交入；入库单由系统在识别后生成；测试模式不实际发消息", action: "开始识别", docs: true },
      { title: "识别", sub: "目标检测 + 条码 + 文字识别", req: ["运单号完整（字母+数字）", "段码 3~4 段、格式合法", "段码能映射到大区", "条码与文字识别结果一致", "整图/段码清晰度达标"], entry: "面单照片或视频帧进入 识别接口", exit: "全部满足 → 已暂存待分拣；任一不满足 → 待复核", flow: ["目标检测", "条码解码", "运单文字识别", "段码结构化", "质量校验"], msg: "异常写入异常记录，进入复核队列", action: "打开复核台" },
      { title: "复核", sub: "人工确认 / 改字段 / 驳回", req: ["看原图核对运单号、段码", "确认收件人、电话、承运商", "不一致可手动修改并留痕", "确认无误后通过上架，异常则驳回"], entry: "扫描件状态为待复核", exit: "通过 → 已暂存待分拣并分配货位；驳回 → 已驳回", flow: ["看原图", "核对字段", "改判/通过", "分配货位"], msg: "复核结果写入修改记录和异常记录，主管可见", action: "打开复核台" },
      { title: "分拣", sub: "段码映射 / 格口落格", req: ["扫描件已暂存待分拣", "段码能映射到线路编号", "目标格口未爆格", "落格后状态为已落格"], entry: "自动放行或复核通过，状态为已暂存待分拣", exit: "写入格口和已落格状态，进入集包", flow: ["读段码", "查路由", "选格口", "落格"], msg: "落格写审计日志；爆格提醒主管", action: "打开分拣台" },
      { title: "集包", sub: "同路线装袋 / 封包", req: ["同路线、同一天", "袋未封口且有容量", "生成袋号和袋内明细", "打印条码袋牌"], entry: "至少一件已落格", exit: "封包成功，状态为已封包", flow: ["开袋", "装件", "封包", "打袋牌"], msg: "封包后通知主管安排入区；测试模式跳过真实消息", action: "核对入库单" },
      { title: "发运", sub: "入区 / 装车 / 发运", req: ["袋已封包", "分配入区货位", "按班次生成发运计划", "打印随车单"], entry: "袋状态为已封包", exit: "入区后发运", flow: ["入区", "排班", "装车", "发运"], msg: "发运通知主管和全员群；测试模式不实际发送", action: "打开发运打印" },
    ];
    const shelfZones = computed(() => {
      const zs = Array.from(new Set(shelves.value.map(s => s.zone || "待定")));
      return ["全部"].concat(zs);
    });
    const shelfUsage = computed(() => {
      const total = shelves.value.length;
      const used = shelves.value.filter(s => Number(s.used || 0) > 0).length;
      return { used, total, pct: total ? Math.round(used / total * 100) : 0 };
    });
    const shelfRacks = computed(() => {
      const rows = shelves.value.filter(s => shelfZone.value === "全部" || (s.zone || "待定") === shelfZone.value);
      const map = {};
      for (const s of rows) {
        const m = String(s.code || "").match(/^(.+)-R(\d+)-(\d+)$/);
        if (!m) continue;
        const key = (s.zone || "待定") + "|R" + m[2];
        if (!map[key]) map[key] = { zone: s.zone || "待定", rack: "R" + m[2], slots: [] };
        map[key].slots.push({ no: Number(m[3]), code: s.code, used: Number(s.used || 0) > 0 });
      }
      const out = Object.values(map);
      out.forEach(r => { r.slots.sort((a, b) => a.no - b.no); r.used = r.slots.filter(x => x.used).length; r.total = r.slots.length; });
      return out.sort((a, b) => (a.zone + a.rack).localeCompare(b.zone + b.rack));
    });
    const unloadDocs = computed(() => [docs.value[2]]);
    const stageDetail = computed(() => stageDetails[stageDetailIdx.value] || {});
    const docs = computed(() => {
      const d = todayStr.replace(/-/g, "");
      return [
        { kind: "入库单", no: "RK-" + d + "-001", qty: total.value || cfg.value.samples, route: "全部大区" },
        { kind: "出库单", no: "CK-" + d + "-001", qty: total.value || cfg.value.samples, route: "西南 / 华东" },
        { kind: "随车单", no: "SC-" + d + "-001", qty: total.value || cfg.value.samples, route: "川A12345" }
      ];
    });
    const events = ref([]);
    const statusText = ref("点“开始测试”，从卸车开始跑一遍完整流程。");
    const cfg = ref({ samples: 50, unload: 1, detect: 3, review: 0.02, sort: 0.02 });
    const metrics = ref({ map: "0", ocr: "0", correct: "0", avg: "0" });
    const autoPassed = ref(0);
    const reviewInitial = ref(0);
    const autoRate = computed(() => total.value ? Math.round(autoPassed.value / total.value * 100) : 0);
    const reviewRate = computed(() => total.value ? Math.round(reviewInitial.value / total.value * 100) : 0);
    const editing = ref(false);
    const draft = ref({});
    const showImage = ref("");
    const manualRoute = ref("");
    const passRate = computed(() => total.value ? Math.round(reviewed.value / total.value * 100) : 0);
    const batchRows = computed(() => {
      const map = {};
      for (const r of [...reviewRows.value, ...sortRows.value]) map[r.scan_id] = r;
      return Object.values(map).slice(0, 60);
    });
    const imgUrl = (p) => String(p || "").startsWith("/static/") ? p : "/api/image?path=" + encodeURIComponent(p || "");
    const agentScore = computed(() => total.value ? String(autoRate.value) : "--");
    const agentText = computed(() => total.value
      ? "本批共 " + total.value + " 件，自动放行 " + autoPassed.value + " 件，需复核 " + reviewInitial.value + " 件；已复核 " + reviewed.value + " 件，驳回 " + rejected.value + " 件。只统计本批实际处理结果，不使用模拟精度。"
      : "等待本批数据加载后，再根据实际件数、自动放行和复核结果生成分析。");
    const sleep = (ms) => new Promise(r => setTimeout(r, ms));
    const now = () => new Date().toTimeString().slice(0, 8);
    const addEvent = (text) => events.value.unshift({ t: now(), text });
    function showToast(text) {
      toast.value = text;
      if (toastTimer) clearTimeout(toastTimer);
      toastTimer = setTimeout(function () { toast.value = ""; }, 4200);
    }
    function openDoc(d) {
      showStageDetail.value = false;
      showStorageHelp.value = false;
      if (d.kind === "随车单") showArrival.value = true;
      else if (d.kind === "入库单") showInbound.value = true;
      else if (d.kind === "出库单") showOutbound.value = true;
      else showShip.value = true;
    }
    function confirmArrival() {
      arrivalConfirmed.value = true;
      showArrival.value = false;
      addEvent("随车单核对完成，开始卸车");
      showToast("到车核对完成：随车单、封签、件数一致，自动开始卸车识别。");
      start();
    }
    function confirmInbound() {
      inboundConfirmed.value = true;
      try { localStorage.setItem("whs_test_inbound", JSON.stringify(docs.value)); } catch (e) {}
      showInbound.value = false;
      addEvent("入库单已生成并核对");
      showToast("入库单已核对，下一步核对出库单。");
      showOutbound.value = true;
    }
    function confirmOutbound() {
      outboundConfirmed.value = true;
      showOutbound.value = false;
      showShip.value = true;
      addEvent("出库单已核对");
      showToast("出库单已核对，下一步打印随车单并确认发运。");
    }
    function finishShip() {
      stage.value = 5; percent.value = 100;
      statusText.value = "测试完成：卸车 → 识别 → 复核 → 分拣 → 集包 → 发运。";
      addEvent("随车单已交付，发运完成");
      loadField();
      showShip.value = false; showDone.value = true;
    }
    const chuteColor = (level) => level === "alert" ? "#ef4444" : (level === "warn" ? "#f59e0b" : (level === "hold" ? "#8b5cf6" : "#10b981"));
    async function loadShelves() {
      try {
        const url = storageMode.value === "bag" ? "/api/stats/bag-slots?include_demo=1" : "/api/stats/shelves?include_demo=1";
        shelves.value = await api(url);
        if (shelfZone.value === "全部") return;
        if (!shelves.value.some(s => (s.zone || "待定") === shelfZone.value)) {
          const z = Array.from(new Set(shelves.value.map(s => s.zone || "待定")))[0];
          if (z) shelfZone.value = z;
        }
      } catch (e) { shelves.value = []; }
    }
    async function loadSortMeta() {
      try { chuteList.value = await api("/api/chutes"); } catch (e) { chuteList.value = []; }
      try { segMap.value = await api("/api/segment-map"); } catch (e) { segMap.value = []; }
    }
    function suggestFor(r) {
      const prefix = String(r.segment || "").slice(0, 3);
      const carrier = String(r.carrier || "");
      const hit = segMap.value.find(x => x.prefix === prefix && (!carrier || x.carrier === carrier))
        || segMap.value.find(x => x.prefix === prefix);
      const route = hit ? hit.route_no : "";
      const ch = chuteList.value.find(c => c.route_no === route) || null;
      return { route: route, zone: ch ? ch.zone : "", chute: ch ? ch.code : "" };
    }
    function chuteOptionsFor(r) {
      const suggestion = suggestFor(r);
      return chuteList.value.slice().sort((a, b) => {
        const az = a.zone === suggestion.zone ? 0 : 1, bz = b.zone === suggestion.zone ? 0 : 1;
        return az - bz || String(a.code).localeCompare(String(b.code));
      });
    }
    async function loadField() {
      try {
        const d = await api("/api/water-level");
        chutes.value = (d.chutes || []).slice().sort((a, b) => Number(b.pct || 0) - Number(a.pct || 0)).slice(0, 8);
      } catch (e) {}
      await loadShelves();
    }
    function clickStage(i) {
      stageDetailIdx.value = i;
      showStageDetail.value = true;
    }
    function setStorage(mode) {
      storageMode.value = mode;
      shelfZone.value = "西南";
      loadShelves();
    }
    function openChute(c) {
      selectedChute.value = c;
      showChute.value = true;
    }
    function chuteAdvice(c) {
      if (!c) return "";
      if (c.level === "alert") return "已爆格：立即换袋，或开同路线备用格口，避免继续投件。";
      if (c.level === "warn") return "接近满载：提前准备空袋，下一波高峰前换袋。";
      if (c.level === "hold") return "HOLD / 待定格：不参与正常发运，需人工确认地址或段码。";
      return "水位正常，保持当前节奏。";
    }
    function printDoc(doc) {
      const w = window.open("", "_blank", "width=760,height=900");
      if (!w) return;
      const rows = [
        ["单据类型", doc.kind],
        ["单据编号", doc.no],
        ["日期", todayStr],
        ["件数", doc.qty + " 件"],
        ["车牌", doc.plate || "-"],
        ["线路 / 大区", doc.route || "-"],
        ["备注", "测试模式模拟单据，仅用于流程演示"]
      ];
      let html = "<html><head><meta charset='utf-8'><title>" + doc.kind + "</title>";
      html += "<style>body{font-family:Microsoft YaHei,Arial;padding:28px;color:#0f172a}h1{font-size:22px}table{width:100%;border-collapse:collapse;margin-top:16px}td{border:1px solid #cbd5e1;padding:9px 12px;font-size:13px}td:first-child{width:150px;background:#f1f5f9;color:#475569}.tip{margin-top:20px;font-size:12px;color:#94a3b8}</style></head><body>";
      html += "<h1>" + doc.kind + "</h1><div>仓库包裹识别与分拣集包系统</div><table>";
      rows.forEach(function (r) { html += "<tr><td>" + r[0] + "</td><td>" + r[1] + "</td></tr>"; });
      html += "</table><div class='tip'>打印后点浏览器返回，回到测试模式继续下一步。</div>";
      html += "<scr" + "ipt>window.onload=function(){window.print()}</scr" + "ipt></body></html>";
      w.document.write(html);
      w.document.close();
    }
    function runStageAction() {
      const i = stageDetailIdx.value;
      showStageDetail.value = false;
      if (i === 0) {
        if (!arrivalConfirmed.value) { showArrival.value = true; return; }
        start(); return;
      }
      if (i === 1) {
        if (stage.value >= 2 || reviewRows.value.length) openReview();
        else start();
        return;
      }
      if (i === 2) {
        if (stage.value >= 2 || reviewRows.value.length) openReview();
        else { statusText.value = "还没有识别完成，先点“开始测试”。"; }
        return;
      }
      if (i === 3) {
        if (stage.value === 3 && !bagNo.value) openSort();
        else statusText.value = "这个环节已完成，仅查看详情。";
        return;
      }
      if (i === 4) {
        if (stage.value >= 4 || bagNo.value) { showInbound.value = true; }
        else if (stage.value === 3) openSort();
        else statusText.value = "复核完成后才能进入分拣。";
        return;
      }
      if (i === 5) { showShip.value = true; }
    }

    function fillDefaults() { cfg.value = { samples: 50, unload: 1, detect: 3, review: 0.02, sort: 0.02 }; }
    function openSim3d() { window.open("/sim3d", "_blank"); }
    function reset() {
      stage.value = -1; percent.value = 0; busy.value = false; total.value = 0;
      reviewed.value = 0; sorted.value = 0; rejected.value = 0; autoPassed.value = 0; reviewInitial.value = 0; reviewRows.value = []; sortRows.value = [];
      sortDone.value = 0; sortPercent.value = 0; bagNo.value = ""; sel.value = null;
      editing.value = false; draft.value = {}; showImage.value = ""; manualRoute.value = "";
      metrics.value = { map: "0", ocr: "0", correct: "0", avg: "0" };
      arrivalConfirmed.value = false; inboundConfirmed.value = false; outboundConfirmed.value = false;
      showArrival.value = false; showInbound.value = false; showOutbound.value = false; showBagLabel.value = false; showShip.value = false; showDone.value = false;
      events.value = []; statusText.value = "已重置，点“开始测试”重新跑。";
    }
    async function clearDemo() {
      try {
        await api("/api/demo/flow/clear", { method: "DELETE" });
        reset();
        showToast("测试数据已清空，正式数据不受影响。");
        loadField();
      } catch (e) { showToast("清空失败：" + e.message); }
    }
    async function loadReview() {
      const rows = await api("/api/scans?status=pending_review&limit=500&include_demo=1");
      reviewRows.value = (rows || []).filter(r => String(r.scan_id || "").startsWith("FLOW-"));
      sel.value = reviewRows.value[0] || null;
    }
    async function start() {
      if (busy.value) return;
      if (!arrivalConfirmed.value) {
        showArrival.value = true;
        statusText.value = "请先核对随车单：司机交单、封签、件数一致后再卸车。";
        return;
      }
      const keepArrival = arrivalConfirmed.value;
      busy.value = true; reset();
      arrivalConfirmed.value = keepArrival;
      try {
        const seed = await api("/api/demo/flow/seed", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ samples: cfg.value.samples }) });
        total.value = seed.samples || 0;
        stage.value = 0; percent.value = 5;
        statusText.value = "正在卸车，共 " + total.value + " 件，预计 " + cfg.value.unload + " 秒。";
        addEvent("开始卸车，" + total.value + " 件");
        await sleep(Math.max(0.2, cfg.value.unload) * 1000);
        stage.value = 1; percent.value = 20;
        statusText.value = "后台正在模拟检测中，预计 " + cfg.value.detect + " 秒：条码 → 运单号 → 段码 → 文字识别。";
        addEvent("进入识别，后台模拟检测");
        await sleep(Math.max(0.2, cfg.value.detect) * 1000);
        stage.value = 2; percent.value = 35;
        await loadReview();
        reviewInitial.value = reviewRows.value.length;
        autoPassed.value = Math.max(0, total.value - reviewInitial.value);
        statusText.value = "识别完成，进入复核：弹窗里可以逐件通过或一键复核。";
        addEvent("识别完成，进入复核");
        showReview.value = true;
      } catch (e) {
        statusText.value = "测试启动失败：" + e.message;
      } finally { busy.value = false; }
    }
    function openReview() {
      if (!reviewRows.value.length) loadReview();
      showReview.value = true;
    }
    function startEdit() {
      if (!sel.value) return;
      draft.value = { segment: sel.value.segment || "", receiver: sel.value.receiver || "",
                      phone: sel.value.phone || "", carrier: sel.value.carrier || "" };
      editing.value = true;
    }
    async function saveEdit() {
      if (!sel.value) return;
      try {
        await api("/api/scans/" + sel.value.scan_id, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(draft.value) });
        Object.assign(sel.value, draft.value);
        const row = reviewRows.value.find(x => x.scan_id === sel.value.scan_id);
        if (row) Object.assign(row, draft.value);
        editing.value = false;
        addEvent("手动修改 " + sel.value.biz_no);
        statusText.value = "已保存人工修改，可继续通过上架。";
      } catch (e) { statusText.value = "保存失败：" + e.message; }
    }
    async function approve(r) {
      if (!r) return;
      try {
        const out = await api("/api/scans/" + r.scan_id + "/confirm", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ reviewer: "测试" }) });
        reviewRows.value = reviewRows.value.filter(x => x.scan_id !== r.scan_id);
        sel.value = reviewRows.value[0] || null;
        reviewed.value += 1; percent.value = Math.min(55, 35 + reviewed.value);
        addEvent("复核通过 " + r.biz_no);
        showToast("上架成功：暂存位 " + (out.shelf || "自动分配") + "，下一步去分拣。");
        loadField();
        if (!reviewRows.value.length) { showReview.value = false; await enterSort(); }
      } catch (e) { statusText.value = "复核失败：" + e.message; }
    }
    async function reject(r) {
      if (!r) return;
      const reason = window.prompt("驳回原因（会退回重拍区，不进入分拣）", "面单读不出，需要重拍");
      if (reason === null) return;
      try {
        await api("/api/scans/" + r.scan_id + "/reject?reviewer=测试&note=" + encodeURIComponent(reason || "人工驳回"), { method: "POST" });
      } catch (e) { statusText.value = "驳回失败：" + e.message; return; }
      reviewRows.value = reviewRows.value.filter(x => x.scan_id !== r.scan_id);
      sel.value = reviewRows.value[0] || null;
      rejected.value += 1;
      metrics.value.correct = Math.max(0, total.value - rejected.value);
      addEvent("退回重拍 " + r.biz_no + "：" + reason);
      showToast("已退回重拍区：" + (reason || "人工驳回") + "；该件不进入分拣。");
      if (!reviewRows.value.length) { showReview.value = false; await enterSort(); }
    }
    async function approveAll() {
      busy.value = true;
      try {
        for (const r of reviewRows.value.slice()) {
          await approve(r);
          if (cfg.value.review > 0) await sleep(cfg.value.review * 1000);
        }
        if (!reviewRows.value.length) { showReview.value = false; await enterSort(); }
      } finally { busy.value = false; }
    }
    async function enterSort() {
      stage.value = 3; percent.value = 55;
      if (!segMap.value.length) await loadSortMeta();
      const rows = await api("/api/scans?status=stored&limit=600&include_demo=1");
      sortRows.value = (rows || []).filter(r => String(r.scan_id || "").startsWith("FLOW-"));
      const picks = {};
      sortRows.value.forEach(r => { picks[r.scan_id] = suggestFor(r).chute || ""; });
      pickedChute.value = picks;
      sortPage.value = 1;
      sortDone.value = 0; sortPercent.value = 0; bagNo.value = "";
      statusText.value = "复核完成，进入分拣：弹窗里点“开始分拣集包”。";
      addEvent("复核完成，进入分拣");
      showSort.value = true;
    }
    function openSort() { if (!sortRows.value.length) enterSort(); else showSort.value = true; }
    async function sortOne(r) {
      if (!r || busy.value || r._done) return;
      try {
        const ch = pickedChute.value[r.scan_id] || "";
        const out = await api("/api/scans/" + r.scan_id + "/sort" + (ch ? "?chute=" + encodeURIComponent(ch) : ""), { method: "POST" });
        r._done = true; r.status = "sorted";
        sortDone.value += 1; sorted.value += 1;
        sortPercent.value = Math.round(sortDone.value / Math.max(1, sortViewRows.value.length) * 60);
        addEvent("手动落格 " + r.biz_no + " → " + (out.chute || ""));
        showToast("已落格：" + r.biz_no + " → " + (out.chute || "格口") + "（" + (out.route_no || "") + "）");
      } catch (e) {
        statusText.value = "落格失败：" + e.message;
        showToast("落格失败：" + e.message);
      }
    }
    async function sortAll() {
      busy.value = true;
      try {
        const pending = sortViewRows.value.filter(r => !r._done);
        for (const r of pending) {
          try {
            const ch = pickedChute.value[r.scan_id] || "";
            await api("/api/scans/" + r.scan_id + "/sort" + (ch ? "?chute=" + encodeURIComponent(ch) : ""), { method: "POST" });
            r._done = true; r.status = "sorted";
            sortDone.value += 1; sorted.value += 1;
            sortPercent.value = Math.round(sortDone.value / Math.max(1, sortViewRows.value.length) * 60);
            addEvent("落格 " + r.biz_no);
            if (cfg.value.sort > 0) await sleep(cfg.value.sort * 1000);
          } catch (e) {}
        }
        percent.value = 75;
        const route = manualRoute.value.trim() || ((sortViewRows.value[0] && (sortViewRows.value[0].segment || "").split("-")[0]) || "631");
        try {
          const bagIds = sortViewRows.value.map(r => r.scan_id);
          const bag = await api("/api/bags/add", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ route_no: route, scan_ids: bagIds }) });
          bagNo.value = (bag && bag.bag_no) || "";
          if (bagNo.value) {
            await api("/api/bags/" + bagNo.value + "/close", { method: "POST" });
            await api("/api/bags/" + bagNo.value + "/stage", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ slot: "" }) });
            addEvent("集包封包 " + bagNo.value);
          }
        } catch (e) { addEvent("集包提示：" + e.message); }
        sortPercent.value = 100; stage.value = 4; percent.value = 90;
        statusText.value = "集包完成，请核对出库单并打印随车单。";
        addEvent("集包完成，先打印袋牌");
        loadField();
        showSort.value = false;
        showBagLabel.value = true;
      } finally { busy.value = false; }
    }
    onMounted(() => { loadSortMeta(); loadField(); setInterval(loadField, 15000); });
    return { stages, stage, percent, busy, total, reviewed, sorted, reviewRows, sortRows, sortDone, sortPercent,
             sortHint, bagNo, sel, showSettings, showReview, showSort, showDone, showStageInfo, showShip,
             stageInfoTitle, stageInfoText, chutes, manifestPrintUrl, events, editing, draft, showImage,
             showStageDetail, stageDetail, stageDetailIdx, docs, unloadDocs, statusCn, selectedChute, showChute,
             shelves, shelfZone, shelfZones, shelfRacks, shelfUsage, storageMode, showStorageHelp, setStorage, loadShelves,
             chuteList, segMap, pickedChute, suggestFor, chuteOptionsFor,
             sortSource, sortAutoCount, sortReviewCount, sortViewRows, sortPage, sortPageSize, sortPageCount, sortPageRows,
             toast, showArrival, arrivalConfirmed, showInbound, inboundConfirmed, showOutbound, outboundConfirmed, showBagLabel,
             openDoc, confirmArrival, confirmInbound, confirmOutbound, finishShip,
             manualRoute, passRate, batchRows, statusText, cfg, metrics, imgUrl, agentScore, agentText, autoPassed, reviewInitial, autoRate, reviewRate, start, reset, fillDefaults,
             openSettings: () => showSettings.value = true, openReview, openSort, approve, reject, approveAll,
             sortAll, sortOne, startEdit, saveEdit, clickStage, loadField, chuteColor, clearDemo, openSim3d,
             openChute, chuteAdvice, printDoc, runStageAction };
  }
};


const RecognitionHub = {
  template: `
  <div>
    <h1>识别与查件</h1>
    <div class="sub">认一张图、看一段视频，或者直接查一个件</div>
    <div class="row">
      <span class="filter" :class="{on: tab === 'img'}" @click="tab = 'img'">图片识别</span>
      <span class="filter" :class="{on: tab === 'video'}" @click="tab = 'video'">视频检测</span>
      <span class="filter" :class="{on: tab === 'lookup'}" @click="tab = 'lookup'">查件</span>
    </div>
    <div class="embed-view">
      <component :is="tab === 'img' ? 'DemoView' : (tab === 'video' ? 'VideoView' : 'LookupView')"></component>
    </div>
  </div>`,
  components: { DemoView, LookupView },
  setup() {
    const m = (location.hash || "").match(/[?&]tab=(img|video|lookup)/);
    const tab = ref(m ? m[1] : "img");
    return { tab };
  }
};

const LogsView = {
  template: `
  <div>
    <h1>系统日志</h1>
    <div class="sub">谁在什么时候做了什么，全部留痕；<b style="color:#0f172a">只读，任何人不能修改或删除</b></div>

    <div class="panel" style="margin-bottom:14px">
      <div class="row">
        <b>照片存储</b>
        <span class="sub" style="margin:0">{{ photo.files }} 张 · {{ (photo.bytes / 1024 / 1024).toFixed(1) }} MB · 保留 {{ photo.retention_days }} 天</span>
        <span class="sub" style="margin-left:auto;margin:0">待复核/驳回的原图不会被清理</span>
        <button v-if="isAdmin" class="btn" :disabled="cleaning" @click="cleanPhotos">{{ cleaning ? '清理中…' : '立即清理' }}</button>
      </div>
    </div>

    <div class="panel" style="margin-bottom:14px">
      <div class="row" style="flex-wrap:wrap">
        <span class="sub" style="margin:0">日期</span>
        <input type="date" v-model="dateFrom" style="padding:8px 10px;border:1px solid var(--line);border-radius:10px">
        <span class="sub" style="margin:0">至</span>
        <input type="date" v-model="dateTo" style="padding:8px 10px;border:1px solid var(--line);border-radius:10px">
        <select v-model="user" style="padding:8px 10px;border:1px solid var(--line);border-radius:10px;min-width:130px">
          <option value="">全部人员</option>
          <option v-for="u in users" :key="u.name" :value="u.name">{{ u.name }}（{{ u.role_cn || u.role }}）</option>
        </select>
        <select v-model="action" style="padding:8px 10px;border:1px solid var(--line);border-radius:10px;min-width:150px">
          <option value="">全部操作</option>
          <option value="复核确认">复核确认</option>
          <option value="修改单据">修改单据</option>
          <option value="驳回">驳回</option>
          <option value="库单核对">库单核对</option>
          <option value="落格">落格</option>
          <option value="集包">集包</option>
          <option value="封包">封包</option>
          <option value="入区">入区</option>
          <option value="整班发运">整班发运</option>
          <option value="登录">登录</option>
        </select>
        <button class="btn primary" @click="search">查询</button>
        <button class="btn" @click="today">今天</button>
        <button class="btn" @click="week">近 7 天</button>
        <button class="btn" style="margin-left:auto" @click="exportCsv">导出表格</button>
      </div>
    </div>

    <div class="panel">
      <div class="row">
        <b>操作记录</b>
        <span class="tag">{{ total }} 条</span>
        <span class="sub" style="margin-left:auto;margin:0">第 {{ page }} / {{ pages }} 页</span>
      </div>
      <table style="margin-top:10px">
        <thead><tr><th style="width:170px">时间</th><th style="width:120px">操作人</th><th style="width:90px">角色</th><th style="width:150px">操作</th><th>对象</th></tr></thead>
        <tbody>
          <tr v-for="r in items" :key="r.id" @click="openLog(r)"
              :style="{cursor: (r.ref_scan_id || r.ref_bag_no || r.ref_doc_no || r.ref_route) ? 'pointer' : 'default'}">
            <td>{{ (r.at || '').replace('T',' ').slice(0,19) }}</td>
            <td><b>{{ cnUser(r.user_name) }}</b></td>
            <td>{{ roleCn[r.role] || r.role }}</td>
            <td><span class="tag">{{ r.action }}</span>
              <span v-if="r.times > 1" class="tag" style="margin-left:4px;background:#fff7ed;color:#b45309">×{{ r.times }}</span></td>
            <td style="color:#4b5563">{{ r.target_cn || r.target || '-' }}</td>
          </tr>
          <tr v-if="!items.length"><td colspan="5" style="text-align:center;color:#8b93a7;padding:24px">没有记录</td></tr>
        </tbody>
      </table>
      <div class="row" style="margin-top:10px;justify-content:flex-end">
        <button class="btn" :disabled="offset <= 0" @click="prev">上一页</button>
        <button class="btn" :disabled="offset + limit >= total" @click="next">下一页</button>
      </div>
    </div>

    <div v-if="logDetail" class="modal-mask" @click.self="logDetail = null">
      <div class="modal-box" style="max-width:820px">
        <div class="row">
          <b>{{ logDetail.kind === 'scan' ? ('运单 ' + (logDetail.data.biz_no || '-')) : ('袋 ' + (logDetail.data.bag_no || '-')) }}</b>
          <span class="tag">{{ logDetail.kind === 'scan' ? '落格记录' : '袋记录' }}</span>
          <span class="sub" style="margin-left:auto;margin:0">{{ logDetail.at }}</span>
        </div>
        <div v-if="logDetail.kind === 'scan'" style="display:flex;gap:14px;margin-top:12px;align-items:flex-start;flex-wrap:wrap">
          <img v-if="logDetail.data.image_path" :src="'/api/image?path=' + encodeURIComponent(logDetail.data.image_path)"
               style="flex:0 0 320px;width:320px;height:240px;object-fit:contain;background:#0f172a;border-radius:10px">
          <div style="flex:1;min-width:240px">
            <div class="detail-grid">
              <div class="dcell"><span>运单号</span><b>{{ logDetail.data.biz_no || '-' }}</b></div>
              <div class="dcell"><span>段码</span><b>{{ logDetail.data.segment || '-' }}</b></div>
              <div class="dcell"><span>状态</span><b>{{ statusText(logDetail.data.status) }}</b></div>
              <div class="dcell"><span>格口</span><b>{{ logDetail.data.chute || '-' }}</b></div>
              <div class="dcell"><span>暂存位</span><b>{{ logDetail.data.shelf || '-' }}</b></div>
              <div class="dcell"><span>袋号</span><b>{{ logDetail.data.bag_no || '-' }}</b></div>
            </div>
            <div class="kv" style="margin-top:8px">入库时间：{{ (logDetail.data.created_at || '').replace('T',' ') }}</div>
          </div>
        </div>
        <div v-else-if="logDetail.kind === 'bag'" class="kv" style="margin-top:12px">
          袋号：{{ logDetail.data.bag_no }}　大区：{{ logDetail.data.zone }}　件数：{{ logDetail.data.parcel_count }}　货位：{{ logDetail.data.slot || '-' }}
        </div>
        <div v-else class="kv" style="margin-top:12px">
          单号：{{ logDetail.data.doc_no }}　类型：{{ logDetail.data.kind === 'inbound' ? '入库单' : (logDetail.data.kind === 'outbound' ? '出库单' : '随车单') }}
          <template v-if="logDetail.data.kind === 'inbound'">　件数：{{ (logDetail.data.items || []).length }}</template>
          <template v-else>　袋数：{{ (logDetail.data.bags || []).length }}　件数：{{ logDetail.data.total_parcels || '-' }}</template>
        </div>
        <div class="row" style="margin-top:12px;justify-content:flex-end">
          <button class="btn" @click="logDetail = null">关闭</button>
        </div>
      </div>
    </div>
  </div>`,
  setup() {
    const today0 = new Date();
    const fmt = (d) => d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
    const dateFrom = ref(fmt(today0));
    const dateTo = ref(fmt(today0));
    const user = ref("");
    const action = ref("");
    const items = ref([]);
    const total = ref(0);
    const limit = 50;
    const offset = ref(0);
    const users = ref([]);
    const roleCn = { operator: "操作员", supervisor: "主管", admin: "管理员" };
    const logDetail = ref(null);
    const STATUS_CN2 = { stored: "已暂存待分拣", pending_review: "待复核", rejected: "已退回重拍", sorted: "已落格", bagged: "已集包", staged: "已入区", shipped: "已发运" };
    const statusText = (s) => STATUS_CN2[s] || s || "-";
    async function openLog(r) {
      if (r.ref_route) { location.hash = r.ref_route; return; }
      if (r.ref_scan_id) {
        try { logDetail.value = { kind: "scan", data: await api("/api/scans/" + r.ref_scan_id), at: r.at }; } catch (e) {}
      } else if (r.ref_bag_no) {
        try { logDetail.value = { kind: "bag", data: await api("/api/bags/" + encodeURIComponent(r.ref_bag_no)), at: r.at }; } catch (e) {}
      } else if (r.ref_doc_no) {
        const t = r.ref_doc_no;
        const kind = t.startsWith("IN-") ? "inbound" : (t.startsWith("OUT-") ? "outbound" : "trip");
        try {
          const d = await api("/api/documents/" + encodeURIComponent(t) + "?kind=" + kind);
          logDetail.value = { kind: "doc", data: d, at: r.at };
        } catch (e) {}
      }
    }
    const photo = ref({ files: 0, bytes: 0, retention_days: 30 });
    const cleaning = ref(false);
    const isAdmin = (window.__me && window.__me.role) === "admin";
    async function loadPhoto() {
      try { photo.value = await api("/api/maintenance/photos"); } catch (e) {}
    }
    async function cleanPhotos() {
      if (!(await uiConfirm("清理超过保留期的已放行件照片？", "照片清理"))) return;
      cleaning.value = true;
      try {
        const r = await api("/api/maintenance/photos/cleanup", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}) });
        alert("清理完成：删除 " + r.deleted + " 张，释放 " + (r.freed_bytes / 1024 / 1024).toFixed(1) + " MB");
        await loadPhoto();
      } catch (e) { alert("清理失败：" + e.message); }
      finally { cleaning.value = false; }
    }

    async function load() {
      const q = "?date_from=" + dateFrom.value + "&date_to=" + dateTo.value +
                "&user=" + encodeURIComponent(user.value) +
                "&action=" + encodeURIComponent(action.value) +
                "&limit=" + limit + "&offset=" + offset.value;
      try {
        const r = await api("/api/logs" + q);
        items.value = r.items || [];
        total.value = r.total || 0;
      } catch (e) { alert("查日志失败：" + e.message); }
    }
    function search() { offset.value = 0; load(); }
    function today() {
      dateFrom.value = fmt(new Date()); dateTo.value = fmt(new Date()); search();
    }
    function week() {
      const d = new Date(); d.setDate(d.getDate() - 6);
      dateFrom.value = fmt(d); dateTo.value = fmt(new Date()); search();
    }
    function prev() { offset.value = Math.max(0, offset.value - limit); load(); }
    function next() { if (offset.value + limit < total.value) { offset.value += limit; load(); } }
    function exportCsv() {
      const rows = [["时间", "操作人", "角色", "操作", "对象"]].concat(
        items.value.map(r => [(r.at || "").replace("T", " ").slice(0, 19), cnUser(r.user_name), roleCn[r.role] || r.role, r.action, r.target_cn || r.target]));
      const csv = "\ufeff" + rows.map(r => r.map(v => '"' + String(v == null ? "" : v).replace(/"/g, '""') + '"').join(",")).join("\n");
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
      a.download = "系统日志_" + dateFrom.value + "_" + dateTo.value + ".csv";
      a.click();
      URL.revokeObjectURL(a.href);
    }

    const pages = computed(() => Math.max(1, Math.ceil(total.value / limit)));
    const page = computed(() => Math.floor(offset.value / limit) + 1);
    onMounted(async () => {
      try { users.value = await api("/api/users/brief"); } catch (e) {}
      load();
      loadPhoto();
    });
    return { dateFrom, dateTo, user, action, items, total, limit, offset, users, roleCn,
             pages, page, load, search, today, week, prev, next, exportCsv, cnUser,
             photo, cleaning, isAdmin, cleanPhotos, logDetail, openLog, statusText };
  }
};

const VideoView = {
  template: `
  <div>
    <div class="panel" style="margin-bottom:14px">
      <div class="row" style="flex-wrap:wrap">
        <button class="btn primary" @click="pick" :disabled="busy">{{ busy ? '检测中…' : '选择视频' }}</button>
        <input ref="file" type="file" accept="video/*" style="display:none" @change="onFile">
        <span class="sub" style="margin:0">支持 mp4 / mov / webm，按每秒 {{ fps }} 帧抽帧检测</span>
        <span v-if="duration" class="sub" style="margin-left:auto;margin:0">时长 {{ duration.toFixed(1) }} 秒 · 抽 {{ planCount }} 帧</span>
      </div>
      <div v-if="busy" style="margin-top:10px;background:#eff6ff;border-radius:999px;height:8px;overflow:hidden">
        <div :style="{width: progress + '%', height: '100%', background: 'linear-gradient(90deg,#0ea5e9,#2563eb)', transition: 'width .2s'}"></div>
      </div>
    </div>

    <div style="display:flex;gap:16px;align-items:flex-start;flex-wrap:wrap">
      <div class="panel" style="flex:0 0 420px">
        <video ref="video" :src="src" muted playsinline style="width:100%;border-radius:12px;background:#0f172a"
               v-show="src"></video>
        <div v-if="!src" style="height:220px;display:flex;align-items:center;justify-content:center;background:#f1f5f9;border:1px dashed #cbd5e1;border-radius:12px;color:#94a3b8">
          选一段视频，系统会抽帧识别
        </div>
        <div class="sub" style="margin-top:6px">识别结果按时间排列，可对照视频查看</div>
      </div>

      <div class="panel" style="flex:1;min-width:340px">
        <div class="row"><b>检测结果</b><span class="tag">{{ results.length }} 帧</span>
          <span class="sub" style="margin-left:auto;margin:0">{{ summaryText }}</span></div>
        <div style="max-height:520px;overflow:auto;margin-top:8px">
          <div v-for="r in results" :key="r.time" style="display:flex;gap:10px;padding:8px 0;border-bottom:1px dashed #eef2f8">
            <img :src="r.thumb" style="width:70px;height:52px;object-fit:cover;border-radius:8px;border:1px solid var(--line)">
            <div style="min-width:0;flex:1">
              <div style="display:flex;gap:8px;align-items:center">
                <b>{{ r.biz_no || '单号未读出' }}</b>
                <span class="tag" :style="r.ok ? 'background:#ecfdf5;color:#047857' : 'background:#fff7ed;color:#b45309'">
                  {{ r.ok ? '自动放行' : '建议复核' }}
                </span>
                <span class="sub" style="margin-left:auto;margin:0">{{ r.time }}s</span>
              </div>
              <div class="kv">段码 {{ r.segment || '-' }} · 收件人 {{ r.receiver || '-' }}</div>
              <div v-if="!r.ok" class="kv" style="color:#b45309">{{ r.reason }}</div>
            </div>
          </div>
          <div v-if="!results.length" style="color:#8b93a7;text-align:center;padding:30px">还没有结果</div>
        </div>
      </div>
    </div>
  </div>`,
  setup() {
    const file = ref(null);
    const video = ref(null);
    const src = ref("");
    const duration = ref(0);
    const busy = ref(false);
    const progress = ref(0);
    const results = ref([]);
    const fps = 1;
    const MAX_FRAMES = 24;
    const planCount = computed(() => duration.value ? Math.min(MAX_FRAMES, Math.max(1, Math.round(duration.value * fps))) : 0);
    const summaryText = computed(() => {
      if (!results.value.length) return "";
      const ok = results.value.filter(r => r.ok).length;
      return "自动放行 " + ok + " · 需复核 " + (results.value.length - ok);
    });

    function pick() { file.value && file.value.click(); }

    function captureAt(t) {
      return new Promise((resolve) => {
        const v = video.value;
        const done = () => {
          const cv = document.createElement("canvas");
          cv.width = v.videoWidth || 640;
          cv.height = v.videoHeight || 360;
          cv.getContext("2d").drawImage(v, 0, 0, cv.width, cv.height);
          resolve({ time: t, data: cv.toDataURL("image/jpeg", 0.85), thumb: cv.toDataURL("image/jpeg", 0.5) });
        };
        v.addEventListener("seeked", done, { once: true });
        v.currentTime = Math.min(t, Math.max(0, (v.duration || t) - 0.05));
      });
    }

    async function onFile(ev) {
      const f = ev.target.files && ev.target.files[0];
      ev.target.value = "";
      if (!f) return;
      if (src.value) URL.revokeObjectURL(src.value);
      src.value = URL.createObjectURL(f);
      results.value = [];
      progress.value = 0;
      await new Promise((res) => {
        const v = video.value;
        v.onloadedmetadata = () => { duration.value = v.duration || 0; res(); };
        v.load();
      });
      await analyze();
    }

    async function analyze() {
      const v = video.value;
      if (!v || !duration.value) return;
      busy.value = true;
      results.value = [];
      const total = planCount.value;
      const step = duration.value / total;
      const frames = [];
      for (let i = 0; i < total; i++) {
        const t = Math.min(duration.value - 0.05, i * step + step / 2);
        frames.push(await captureAt(t));
        progress.value = Math.round((i + 1) / total * 40);
      }
      // 分批送后端识别，每批 8 帧
      const out = [];
      for (let i = 0; i < frames.length; i += 8) {
        const chunk = frames.slice(i, i + 8);
        try {
          const r = await api("/api/recognize/batch", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ images: chunk.map(c => c.data), mode: "auto" })
          });
          (r.items || []).forEach((it, j) => {
            const c = chunk[j];
            const checks = it.checks || [];
            const bad = !it.biz_no || !it.segment || checks.some(x => x[0] === "biz_no_complete" && !x[1]);
            out.push({ time: c.time.toFixed(1), thumb: c.thumb, biz_no: it.biz_no, segment: it.segment,
                       receiver: it.receiver, ok: !bad,
                       reason: bad ? "单号或段码不全，建议人工复核" : "" });
          });
        } catch (e) { /* 跳过失败批次 */ }
        progress.value = 40 + Math.round((i + chunk.length) / frames.length * 60);
      }
      out.sort((a, b) => parseFloat(a.time) - parseFloat(b.time));
      results.value = out;
      busy.value = false;
      progress.value = 100;
    }

    return { file, video, src, duration, busy, progress, results, fps, planCount, summaryText, pick, onFile };
  }
};

const MonitorHub = {
  template: `
  <div>
    <h1>视频检测与日志</h1>
    <div class="sub">上传一段流水线视频，系统抽帧识别；操作留痕也在这一页</div>
    <div class="row">
      <span class="filter" :class="{on: tab === 'video'}" @click="tab = 'video'">视频检测</span>
      <span class="filter" :class="{on: tab === 'logs'}" @click="tab = 'logs'">系统日志</span>
    </div>
    <div class="embed-view">
      <component :is="tab === 'video' ? 'VideoView' : 'LogsView'"></component>
    </div>
  </div>`,
  components: { VideoView, LogsView },
  setup() {
    const tab = ref("video");
    return { tab };
  }
};

const ResourcesView = {
  template: `
  <div>
    <h1>车辆与运力</h1>
    <div class="sub">车辆进出存、按车查件、发运路线</div>

    <div class="embed-view">
      <component :is="'VehiclesView'"></component>
    </div>
  </div>`,
  components: { VehiclesView },
  setup() {
    return {};
  }
};

const routes = [
  { path: "/dashboard", component: DashboardView },
  { path: "/water", component: WaterView },
  { path: "/storage", component: StorageView },
  { path: "/weigh", component: WeighView },
  { path: "/messages", component: MessagesView },
  { path: "/documents", component: DocumentsView },
  { path: "/lookup", component: LookupView },
  { path: "/demo", component: DemoView },
  { path: "/review", component: ReviewView },
  { path: "/sort", component: SortView },
  { path: "/monitor", component: MonitorView },
  { path: "/assistant", component: AssistantView },
  { path: "/water-hub", component: WaterHub },
  { path: "/recognition-hub", component: RecognitionHub },
  { path: "/monitor-hub", component: MonitorHub },
  { path: "/stats-hub", component: StatsHub },
  { path: "/docs-hub", component: DocsHub },
  { path: "/logs", component: LogsView },
  { path: "/resources", component: ResourcesView },
  { path: "/vehicles", component: VehiclesView },
  { path: "/stats", component: StatsView },
  { path: "/exceptions", component: ExceptionsView },
  { path: "/team", component: TeamView },
  { path: "/", redirect: "/dashboard" }
];

const SVG = (d) => '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' + d + '</svg>';
const ICONS = {
  review: SVG('<path d="M9 11l3 3 8-8"/><path d="M20 12v6a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h9"/>'),
  sort: SVG('<path d="M21 8l-9-5-9 5 9 5 9-5z"/><path d="M3 8v8l9 5 9-5V8"/><path d="M12 13v8"/>'),
  team: SVG('<circle cx="9" cy="8" r="3"/><path d="M3 20a6 6 0 0 1 12 0"/><circle cx="17" cy="9" r="2.5"/><path d="M15 20a5 5 0 0 1 6-4.9"/>'),
  vehicle: SVG('<rect x="1" y="6" width="14" height="10" rx="2"/><path d="M15 10h4l3 3v3h-7z"/><circle cx="6" cy="18" r="2"/><circle cx="18" cy="18" r="2"/>'),
  alert: SVG('<path d="M10.3 4.3L2.6 18a2 2 0 0 0 1.7 3h15.4a2 2 0 0 0 1.7-3L13.7 4.3a2 2 0 0 0-3.4 0z"/><path d="M12 9v4"/><path d="M12 17h.01"/>'),
  stats: SVG('<path d="M4 20V10"/><path d="M10 20V4"/><path d="M16 20v-7"/><path d="M22 20H2"/>'),
  monitor: SVG('<rect x="2" y="6" width="14" height="12" rx="2"/><path d="M16 10l6-3v10l-6-3z"/>'),
  doc: SVG('<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/><path d="M8 13h8"/><path d="M8 17h5"/>'),
  inbox: SVG('<path d="M4 5h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2z"/><path d="M2 7l10 7 10-7"/>'),
  chat: SVG('<path d="M21 11a8 8 0 0 1-11.6 7.1L4 20l1.9-5.4A8 8 0 1 1 21 11z"/>'),
  bot: SVG('<rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 4v4"/><circle cx="9" cy="14" r="1"/><circle cx="15" cy="14" r="1"/><path d="M9 17h6"/>'),
  upload: SVG('<path d="M12 16V4"/><path d="M7 9l5-5 5 5"/><path d="M4 20h16"/>'),
  print: SVG('<path d="M6 9V3h12v6"/><rect x="3" y="9" width="18" height="8" rx="2"/><path d="M6 17h12v4H6z"/>'),
  search: SVG('<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/>'),
  package: SVG('<path d="M21 8l-9-5-9 5 9 5 9-5z"/><path d="M3 8v8l9 5 9-5V8"/><path d="M12 13v8"/>'),
  camera: SVG('<path d="M4 8h3l2-3h6l2 3h3a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V9a1 1 0 0 1 1-1z"/><circle cx="12" cy="13" r="3.5"/>'),
  image: SVG('<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8.5" cy="9.5" r="1.5"/><path d="M21 16l-5-5-6 6"/>'),
  mic: SVG('<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0"/><path d="M12 18v3"/>'),
  scale: SVG('<path d="M12 3v18"/><path d="M7 8h10"/><path d="M4 21h16"/><path d="M7 8l-3 7a3.5 3.5 0 0 0 6 0z"/><path d="M17 8l-3 7a3.5 3.5 0 0 0 6 0z"/>'),
  water: SVG('<path d="M12 3s6 6.5 6 10.5a6 6 0 0 1-12 0C6 9.5 12 3 12 3z"/><path d="M9 14a3 3 0 0 0 3 3"/>'),
  grid: SVG('<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>'),
  lookup: SVG('<circle cx="10.5" cy="10.5" r="6.5"/><path d="M20 20l-4.2-4.2"/><path d="M8 10.5h5"/><path d="M10.5 8v5"/>')
};

const App = {
  template: `
  <aside>
    <div class="brand">
      <div class="mark" v-html="ICONS.sort"></div>
      <div><b>仓库分拣系统</b><span>收货 · 分拣 · 集包 · 发运</span></div>
    </div>
    <a class="item" :class="{active: isActive('/dashboard')}" href="#/dashboard"><span class="ico" v-html="ICONS.grid"></span>工作台</a>
    <a class="item" :class="{active: isActive('/review')}" href="#/review"><span class="ico" v-html="ICONS.review"></span>复核台</a>
    <a class="item" href="/station" title="固定工位：扫码枪 + 相机自动入库"><span class="ico" v-html="ICONS.camera"></span>工位采集</a>
    <a class="item" :class="{active: isActive('/sort')}" href="#/sort"><span class="ico" v-html="ICONS.sort"></span>分拣台</a>
    <a class="item" :class="{active: isActive('/recognition-hub')}" href="#/recognition-hub"><span class="ico" v-html="ICONS.search"></span>识别与查件</a>
    <a class="item" :class="{active: isActive('/docs-hub')}" href="#/docs-hub"><span class="ico" v-html="ICONS.doc"></span>单据与过磅</a>
    <a v-if="canSee(['supervisor','admin'])" class="item" :class="{active: isActive('/water-hub')}" href="#/water-hub"><span class="ico" v-html="ICONS.water"></span>水位与排班</a>
    <a v-else class="item" :class="{active: isActive('/water')}" href="#/water"><span class="ico" v-html="ICONS.water"></span>格口水位</a>
    <template v-if="canSee(['supervisor','admin'])">
      <a class="item" :class="{active: isActive('/resources')}" href="#/resources"><span class="ico" v-html="ICONS.vehicle"></span>车辆与运力</a>
      <a class="item" :class="{active: isActive('/stats-hub')}" href="#/stats-hub"><span class="ico" v-html="ICONS.stats"></span>统计与日志</a>
    </template>
    <a class="item" :class="{active: isActive('/messages')}" href="#/messages"><span class="ico" v-html="ICONS.inbox"></span>消息
      <span v-if="msgBadge" class="nav-badge">{{ msgBadge }}</span>
    </a>
    <a class="item" :class="{active: isActive('/assistant')}" href="#/assistant"><span class="ico" v-html="ICONS.chat"></span>智能助手</a>
    <div class="foot">
      <span>{{ me ? (me.name + ' · ' + me.role_cn) : '' }}</span>
      <button class="logout" @click="logout">退出登录</button>
    </div>
  </aside>
  <main><router-view /></main>`,
  setup() {
    const route = useRoute();
    const me = ref(null);
    const waterBadge = ref(0);
    const waterTip = ref("");
    const msgBadge = ref(0);
    const isActive = (p) => route.path.startsWith(p);
    const canSee = (roles) => !me.value || roles.indexOf(me.value.role) >= 0;

    async function logout() {
      try { await api("/api/auth/logout", { method: "POST" }); } catch (e) {}
      location.href = "/login";
    }

    async function watchMessages() {
      try {
        const d = await api("/api/messages/unread");
        msgBadge.value = (d.total || 0) + (d.broadcast || 0);
      } catch (e) {}
    }

    async function watchWater() {
      try {
        const d = await api("/api/water-level");
        const short = Math.max(0, (d.staff_suggest || 0) - (d.staff_actual || 0));
        const low = d.pph_status === "low" || d.pph_status === "warn";
        const full = (d.chutes || []).filter(c => c.level === "alert").length;
        if (full > 0) {
          waterBadge.value = full;
          waterTip.value = "有 " + full + " 个格口爆格，去格口水位页换袋";
        } else if (low && short > 0) {
          waterBadge.value = short;
          waterTip.value = "吞吐" + (d.pph_status === "low" ? "落后" : "略低") + "，缺 " + short + " 人";
        } else {
          waterBadge.value = 0;
          waterTip.value = "";
        }
        if (waterBadge.value) notifyWater(d, short);
      } catch (e) {}
    }

    function notifyWater(d, short) {
      // 只发站内消息，不再弹浏览器通知，避免重复打扰
      const KEY = "whs_staff_notified";
      const last = Number(localStorage.getItem(KEY) || 0);
      if (Date.now() - last < 30 * 60 * 1000) return;
      localStorage.setItem(KEY, String(Date.now()));
      api("/api/water-level/alert", { method: "POST" }).catch(() => {});
    }

    onMounted(async () => {
      try { me.value = await api("/api/auth/me"); window.__me = me.value; } catch (e) {}
      watchWater();
      setInterval(watchWater, 60000);
      watchMessages();
      setInterval(watchMessages, 20000);
    });
    return { isActive, me, canSee, ICONS, waterBadge, waterTip, msgBadge, logout };
  }
};

const app = createApp(App);
app.component('VideoView', VideoView);
app.component('FlowDemoView', FlowDemoView);
app.component('LogsView', LogsView);
app.config.globalProperties.ICONS = ICONS;
app.use(createRouter({ history: createWebHashHistory(), routes })).mount("#app");
