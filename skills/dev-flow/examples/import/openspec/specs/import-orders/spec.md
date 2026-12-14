# import-orders Specification

## Purpose

约束导入已有订单与新增订单混合文件时的写入行为，确保金额冲突不会造成历史订单被覆盖或者新订单部分落库。示例只考虑文件内单号互不重复的情况。

## Requirements

### Requirement: Import existing orders
The importer SHALL reject the entire file if any order already exists.

#### Scenario: Mixed file
- **WHEN** 已有 A=100，文件包含 A=100 和 B=60
- **THEN** 返回重复错误，保留 A，B 不写入

#### Scenario: Conflicting amount
- **WHEN** 已有 A=100，文件包含 B=60 和 A=120
- **THEN** 返回金额冲突，保留 A，B 不写入

### Requirement: Import new orders
The importer SHALL insert new orders with their original amounts.

#### Scenario: New order
- **WHEN** 库为空，文件只有 B=60
- **THEN** 新增 B=60
