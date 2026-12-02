# 前端规则：default

- 技术栈：web
- 令牌文件：`studio/static/styles.css`
- 主强调色：未发现可解析的声明
- 间距网格：未发现可解析的声明
- 业务目录：`studio/static/`
- 自建组件目录：`studio/static/components.js`、`studio/static/styles.css`
- 禁用原始控件：未声明
- 请求层：`studio/static/app.js`、`studio/static/direct-revision-log.js`、`studio/static/direct-shot-detail.js`、`studio/static/direct-view.js`、`studio/static/handoff.js`、`studio/static/review-cut.js`、`studio/static/studio-host.js`、`studio/static/video-actions.js`
- 渐变策略：report
- 生效硬拦键：`color-literals`、`important`、`inline-style`、`lib-internal-selector`、`mini-unit-mix`、`pixel-washed-token`、`reading-layer-heading-static`、`request-in-page`、`shadow-literal`、`tailwind-arbitrary-font`、`typography-contract-inversion`、`typography-parity`、`web-unit-mix`

## 本地施工铁律（来自跨技术栈 UI 宪法）

- 颜色、阴影、间距与圆角走令牌和 4/8 倍数网格，业务层不写死字面值。
- 业务页经自建薄壳组件收口（仅露语义变体），不写 `!important` 或覆写组件库内部类名。
- 排版用流式容器与统一间距，不用固定像素绝对定位硬拼布局。
- 数据页补齐五态（理想、骨架屏加载、引导空态、可重试报错、超长截断 + `tabular-nums` 等宽数字）。
- 视觉去套娃框、90% 中性色 + 1 主品牌色；改版或美化先看参考图并过组件四态试衣间。
