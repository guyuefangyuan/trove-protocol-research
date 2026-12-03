# OnBuy 本地挂牌索引证据门 — 2026-09-17

## 审计范围

审计 `OnBuy` 的单一 numeric 字段是否为持久化 marketplace listing id，或客户端本地挂牌数组索引。

## 当前服务端状态

`handlers/economy.go` 当前将 numeric 字段直接传入 `PurchaseMarketplaceListing`；服务端没有把该字段误转换为 opaque token，也没有伪造商品/支付结果。商城购买会执行持久化挂牌状态迁移、credits 扣除、物品发放和订单记录。

## 证据结论

当前源码和已保存客户端证据不足以证明 `OnBuy` numeric 字段的本地数组索引语义，也没有找到可靠的客户端挂牌同步路径来建立 `localIndex -> durableListingID` 映射。与 `CancelListingInternal` 不同，不能把取消请求的结论直接套用于购买请求。

因此本轮不修改 `OnBuy` 为本地索引解析，不添加猜测性映射，也不改变现有成功/失败路径。若后续 IDA 证据确认其为本地索引，必须先实现并验证权威挂牌列表同步，再切换购买入口；在此之前直接使用服务端 durable id 是当前唯一已实现且可审计的购买语义。

## 验证

未新增测试文件，递归 `*_test.go` 数量保持为 0。已执行：

```text
gofmt -w handlers/economy.go handlers/extended.go server/marketplace.go database/marketplace.go
go vet ./server ./handlers
go build ./...
```

均通过。
