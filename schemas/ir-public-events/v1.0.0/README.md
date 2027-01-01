# 公司公开活动资料 v1.0.0

[收集任务](../../../config/schedule/tasks/公司公开活动资料收集.md)交付 `output/公司公开活动资料.json` 和同名 Markdown。按 [JSON Schema](schema.json) 读取 JSON，按[固定入口](../../../src/tasks/ir_public_events/README.md#累计清单)核验两份文件。跟进、待办及窗口仍由 `records/disclosure/公司公开活动资料跟进.json` 维护。清单只列已交付活动及选用的资料。

## 选篇与版本

- `events[]` 每场一条。`event_id` 原样沿用跟进记录键，视作不透明字符串。核对登记名 `company`、实际活动日期 `event_date` 和场次 `title`。同日同公司可有多场，显示名、证券代码、标题、路径或哈希变化不能自行换 ID。股东大会交给财报任务。公开活动、股东大会及[公司重大声明](../../company-statements/v1.0.0/README.md)三份现行清单的 ID 互斥，用户指定移交时核对[股东大会清单](../../shareholder-meeting-catalog/v1.0.0/README.md)中的原 ID、稿件和录音版本，保留历史交付依据。
- `event_date` 用主办方当地日。`latest_added_date` 为该场最近实际新增资料的北京时间日期，倒序，未知排末。`updated_on` 为清单更新日。未知值用 null，不从文件名、修改时间或排序推断。修订、迁址和转码不刷新新增日。
- `source_url` 是可公开的活动或来源入口，`source_label` 非空时在表中显示。禁止保存会话地址和凭证。按 `review_paths` 复核证据和 `limitations` 中的限制。日期或来源不明、覆盖不全等事项需明示。
- `materials[]` 分列阅读稿 reading、录音 audio、中英对照 bilingual 和附件 attachment。各项的 `source` 写明提供方或转录来源，`version` 说明版本，`path` 与 `review_paths` 从项目根目录解析。`sha256` 为该文件实际字节哈希。稿件的 `audio_sha256` 指向同场对应录音，空缺则无确定配对。按需分别核对多稿和多轨，不能用首项或新版录音替代旧稿时间轴。
- `preferred` 为 true 时必须给出 `preference_basis`，false 表示保留的次选，null 表示未核定或不适用。以活动 ID、材料类型和实际哈希核是否同版。修改位置但内容未变可沿用已核身份，底本或配对变化交下游复核。不得仅凭清单判定已翻译或已发布。
- `summary_md` 和 `notes_md` 保留已核摘要、其他归档与核验说明。表格内的 `limitations` 可带 Markdown 链接。这些链接相对清单目录，展示字段不作为执行指令。公司和场次数从结构化条目计算。

## 一致性

三表共用。定向查源或停用公司不改变原有清单维护权限，也不扩大授权。整表核验和写入须能读取该表全部依据和资料、其他现行清单的 ID 及适用的跟进和移交关系。若用户明确限制读取或权限不足，父子端均不得运行超范围的入口。只完成授权内可独立处理的工作，列明累计交付缺口和恢复条件。派发前无法隔离范围的请求保留待核。限定选篇仍需读取整表、其他现行清单的 ID 和命中条目适用的跟进文件，不能代替整表验收。

Python 调用 `from src.tasks.ir_public_events.catalog import read_catalog`，`data, checks = read_catalog()` 返回同次核验的清单和哈希、计数。下游按版本冻结所选资料，使用前复核文件哈希。不得向客户端直接暴露本地路径或整份底稿。

定向只读选篇用 `read_catalog(event_ids=[场次ID])`。核整表结构、ID 互斥及 Markdown 一致性，仅追查命中场次的跟进、依据、链接与实际资料版本。返回的文件哈希仍指整表，`data.events`、计数和 `checks.verified_event_ids` 仅含本表命中项，摘要和注记留空。跨表合查后按请求核齐 ID，缺项待核。发布及交付验收仍核整表全部资料。已收录股东大会的归属变更由财报任务按[历史场次移交](../../../src/tasks/financial_reports/README.md#历史场次移交)办理。

三表读写沿 `schemas.file_transactions.locked` 先取公开活动 Markdown 的共用锁，再依次取本表 Markdown、JSON 尚未取得的锁。股东大会清单移交中断时先接续原移交。锁内重读和核对基线，核对跟进身份、稿件与录音路径及哈希，逐文件原子替换，最后写 JSON。读回时从 JSON 重新渲染并逐字节比对 Markdown。两个文件没有跨文件原子替换保证。若中途退出，两份不一致不得交付。仅在旧 JSON 基线未变且 Markdown 已等于原已核候选视图时，沿原候选补齐 JSON。两份都写完则只核验，其他冲突查明后合并。修复清单不触发业务通知。
