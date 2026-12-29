# 06 前端 SPA

## 1. 一个文件的结构

backend/static/vue/app.js：

    1-20    api() 请求封装、cnUser、today
    24-...  每个页面一个 const XxxView = { template, setup }
    4125    routes 路由表
    4177    App 左侧导航 + <router-view>
    4260    createApp().use(router).mount('#app')

没有构建步骤，浏览器直接加载 vue.global.prod.js + app.js。

## 2. api() 封装

    async function api(url, opts) {
      const r = await fetch(url, opts);
      if (r.status === 401) { location.href = "/login"; throw ... }
      if (!r.ok) { 取 detail 抛错 }
      return r.json();
    }

所有页面都用它，所以 401 会统一跳登录，错误统一显示后端中文 detail。

## 3. 路由和页面

    /dashboard        工作台
    /review           复核台
    /sort             分拣台
    /recognition-hub  识别与查件（图片识别/视频检测/查件）
    /docs-hub         单据与过磅（库单/到件核对/过磅）
    /water-hub        水位与排班（水位/人员/调度）
    /stats-hub        统计与日志（统计/异常/日志）
    /resources        车辆与运力
    /messages         消息
    /assistant        智能助手

## 4. App 壳

App（app.js:4177）：

- 左侧导航，按角色显示菜单
- watchWater 每 60 秒查水位，爆格/缺人显示红点
- watchMessages 每 20 秒查未读
- 退出登录调 /api/auth/logout

## 5. 组件的通用写法

以复核台为例：

    setup() {
      const pending = ref([]);
      const current = ref(null);
      const form = reactive({...});
      async function load() { pending.value = await api(...) }
      async function select(id) { current.value = await api(...) }
      async function confirm() { await api(..., {method:'POST'}); await load(); }
      onMounted(load);
      return { pending, current, form, load, select, confirm };
    }

模式固定：

1. ref 存状态
2. api() 拉数据
3. 操作后重新 load()
4. onMounted 初始化
5. return 暴露给模板

## 6. 页面之间怎么串

不靠前端共享状态，靠后端：

    复核确认 → scans.status=stored
    分拣台刷新 → 查到 stored
    落格 → sorted
    集包 → bagged
    单据页 → 查 scans/bags
    工作台 → 查 daily_stats

页面跳转用 hash：

    <a href="#/sort">分拣台</a>

## 7. 打印和图片

- 图片：/api/image?path=...，后端限制目录
- 袋牌：/api/bags/{no}/label 返回 PNG
- 单据打印：/doc-print?doc=...&kind=...
- 前端打印预览：window.open 写 A4 HTML，再调 window.print()
