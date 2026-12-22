# 旧版 KNS / 内网镜像 / 子 frame 检索细节（按需）

> 当检索页是**旧版 KNS 5.5 / 内网镜像库**（结果在 iframe/frameset 里）、
> 或首次 `browser_snapshot` 结果为空、或需要翻页/进详情时阅读。
> 新版 kns8s 的普通检索不需要本文件。

## 空结果页的两种情况

- **SPA 异步未加载**：点击搜索按钮后若首次 `browser_snapshot` 结果列表为空，
  不要立即判断失败——SPA 搜索请求可能还在进行，等待 2–3 秒后重新
  `browser_snapshot`；或改用 `browser_navigate` 带 `wait_for` 直接导航到结果 URL。
- **结果在子 frame**：知网内网镜像库 / 旧版 KNS 5.5 部分版本把搜索结果放在
  `<iframe>` / `frameset/<frame>` 内，`browser_snapshot` 现已通过 CDP 自动扫描
  **任意子 frame**（同源 / 跨域 / frameset / 多层嵌套），结果里直接含结果链接。
  每个来自子 frame 的元素都带 `frame_url` 字段标注来源；若仍有
  `frames_needing_confirmation` 提示，说明该 frame 域名未授权，请在
  设置→网络→浏览器站点策略中放行。

## 旧版入口 URL 形态

- `https://<host>/kns/brief/result.aspx?dbprefix=...`
- `.../Kns55/brief/...`

结果页面 URL 不要直接复制到新窗口——`QueryID` 会话态缺失会让页面空白。

## 翻页 / 详情点击

- 翻页按钮 `#Page_next`、条目里的详情链接都在结果 frame 内——**必须用
  `browser_interact ref=<ref>` 点击**，不要按文本定位（`text=` 只作用于顶层文档）。
- 每次翻页 / 进详情后**重新 `browser_snapshot`**，旧 ref 失效。
