# 公司重大声明清单读写

从项目根按[清单契约](../../../schemas/company-statements/v1.0.0/README.md)核对已获授权的原件和依据。维护者负责审核发布身份、完整性、关联关系和版本。程序校验结构、跨表 ID、依据路径、材料哈希、链接与两份清单的一致性。

## 读取

```python
from src.tasks.company_statements.catalog import CATALOG, VIEW, read_catalog

data, checks = read_catalog()
```

`CATALOG`、`VIEW` 是相对项目根的 JSON 和 Markdown 路径。可传 `read_catalog(root, event_ids=[声明ID])` 定向读取。按[共用核验范围](../../../schemas/ir-public-events/v1.0.0/README.md#一致性)核对权限，定向读取只追查命中条目的依据和材料。调用方核齐所选 ID，按清单和材料哈希冻结版本，使用前复核。缺表、缺件或版本冲突时报告具体缺口。

## 首次发布、更新与恢复

取得整表维护授权后，从已核 JSON 保留历史条目，按稳定 ID 合并本次变化，完整候选置于 `orch/workpapers/`。下列 `candidate` 为候选路径，`base_sha256` 为合并前的 JSON 文件哈希。仅在确认从未交付且两份文件均不存在时用 `new`。

```sh
.venv/bin/python -m src.tasks.company_statements.catalog --publish "$candidate" --base-sha256 "$base_sha256"
.venv/bin/python -m src.tasks.company_statements.catalog
```

发布后用第二条命令读回，按原选择和依据反查公司、声明、材料、限制与链接。两条命令均返回两份文件的哈希和公司、声明、材料及本地链接数。冲突时核差再合并，禁止只更换基线重提。

沿共用锁顺序先写 Markdown，最后写 JSON。中断后先核原候选及已写版本。两份已写完只核验。仅视图已切换且原 JSON 基线未变时，重提同一已核候选。首次写入仅存视图时，以已核视图哈希接续，候选必须逐字节复现视图。其他缺失或不一致须核清后恢复。
