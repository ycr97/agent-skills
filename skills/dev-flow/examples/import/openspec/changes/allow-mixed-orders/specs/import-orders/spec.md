## MODIFIED Requirements

### Requirement: Import existing orders
The importer SHALL skip identical orders and insert new ones. It SHALL reject the entire file on an amount conflict.

#### Scenario: Mixed file
- **WHEN** 已有 A=100，文件包含 A=100 和 B=60
- **THEN** 保留 A，新增 B=60，返回新增 1、跳过 1

#### Scenario: Conflicting amount
- **WHEN** 已有 A=100，文件包含 B=60 和 A=120
- **THEN** 返回金额冲突，保留 A，B 不写入
