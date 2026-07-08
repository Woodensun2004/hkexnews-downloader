A Python-based crawler for fetching full historical announcements from HKEX, featuring anti-crawler bypass strategies.  
## 💡 1. 项目背景 (Project Overview)  
在构建面向二级市场投资的 AI Agent（如金融研报撰写助手）时，获取高质量、无损的底层基础数据是核心痛点。港交所披露易（HKEXnews）官方网站存在严格的并发限制、动态参数校验以及部分接口的查询 Bug。  本项目旨在突破上述限制，通过逆向分析底层接口，构建一个高可用、支持全量回溯、并能直接作为 Tool/Skill 接入大模型（LLM）的港股公告自动化抓取管线。    
## 🎯 2. 核心技术难点与破局方案 (Core Challenges & Solutions)  
本项目重点解决了在抓取港交所底层数据时遇到的三个核心反爬与系统级障碍：
- 突破 1：动态内部股票ID映射与缓存 (Bypassing Internal stockId Mapping)
  - 痛点： 港交所 POST 搜索接口不接受常规的 5 位股票代码（如 00700），而是采用动态生成的内部 stockId（如腾讯对应 7609）。
  - 解决方案： 逆向抓取并解析了披露易底层的活跃/休市股票字典接口（activestock_sehk_e.json 等）。在本地构建了映射引擎与自动过期缓存（.stock_cache.json），实现了 输入股票代码/中英文名 -> 自动转换为底层 stockId 的无感解析，大幅提升查询成功率。
- 突破 2：绕过前端分页限制与服务端 Bug (Solving Pagination limits & API Date Bugs)
  - 痛点： 官方网页端单页最多显示有限条数；同时其后端的 fromDate/toDate 时间过滤参数存在严重的不稳定 Bug，经常返回错误时间段的数据。
  - 解决方案： 采用“两步走”逆向请求策略：
     1. 先伪造 headers 发送 POST 请求建立 Session 状态，获取该标的在目标时间段内的真实 Total Record Count。
     2. 随后利用 titleSearchServlet.do 接口，强制注入超大 rowRange=9999 参数实现单次全量拉取。
     3. 最后在客户端（Python端）利用 datetime 模块对返回数据进行二次严格日期过滤，彻底修复了官方 API 的数据污染问题。
- 突破 3：适配 LLM 的财报智能窗格 (Smart Date Window for LLM Agents)
  - 痛点： 如果让大语言模型（LLM）自行决定查询日历，极易产生 Token 浪费或因跨度太大被接口阻断。
  - 解决方案： 将金融业务逻辑前置。在 skill_wrapper.py 中内置了“法定财报披露窗格”算法。当用户（或Agent）查询某年年报时，系统自动切片至 次年 1月1日 - 6月30日；查询中报切片至 当年 7月 - 10月。实现了无需 LLM 手动循环调用，即可高并发批量拉取近 N 年核心财报。    
## ⚙️ 3. 系统架构 (Architecture)  
遵循高内聚低耦合原则，代码分为底层引擎与业务代理两层：  
- hkexnews_downloader.py (底层引擎): 纯粹的数据管道。负责处理 requests 会话保持、JSON/HTML 多模态解析、防重定向机制及 PDF 文件的直链并发下载。
- skill_wrapper.py (Agent 包装器): 业务逻辑层。负责承接 LLM 的模糊自然语言意图，计算日期窗格，处理简繁体（如“腾讯”自动映射“騰訊控股”），并输出标准化 Markdown 格式供 LLM 读取。    
## 🚀 4. 核心功能演示 (Quick Demo)  
<img width="1200" height="619" alt="image" src="https://github.com/user-attachments/assets/d1697d23-2619-4be4-8e07-d53811a8a46f" />

<img width="544" height="719" alt="image" src="https://github.com/user-attachments/assets/ebf5e1fd-628d-4d7a-9bff-465ae0a977d2" />
