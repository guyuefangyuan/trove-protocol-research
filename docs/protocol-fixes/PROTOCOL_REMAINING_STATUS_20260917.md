# 服务端协议修复进度 — 2026-09-17

## 已完成的可证实内容

- 商城市场挂牌、购买、领取、批量领取、取消挂牌：已接入持久化托管、订单状态、货币扣除/回滚、物品发放/恢复及 typed 成功/失败回包。
- `CancelListingInternal`：已确认 `[opaque8 correlation_token, numeric client_local_index]`；通过会话本地权威映射解析 durable listing ID，禁止把 token 或 index 当作 durable ID。
- `Upgrade` / `UpgradeItem`：已确认请求字段布局并严格校验；在费用、权限、耐久/属性变更和完成回包尚未被完整证实时保持拒绝，未伪造成功。
- 库存、外观、衰减、捕鱼、世界和 PVP 路由：已按已证实 schema 处理；证据不足或已由 framed 状态机接管的请求继续 typed rejection/no-op。

## 本轮审计结论

`OnUpgradeFinished` 仅证明客户端存在接收回调，当前证据仍不能证明完整字段数量、成功/失败语义、资源扣除和组件同步格式。因此未添加猜测性升级交易。

## 仍需权威证据后才能实现

- 商城商品目录、真实支付/Steam 订单、权益刷新后端；
- 升级和宝石的费用表、权限、随机池、持久化字段和组件回包；
- 批量库存、外观 ownership/slot 语义、衰减请求协议；
- 未识别 framed RPC 的真实 1.0.1110 流量或可靠反编译证据。

## 验证

- `go vet ./server ./handlers`：通过。
- `go build ./...`：通过。
- 递归 `*_test.go`：0 个。
- 未新增测试文件。
