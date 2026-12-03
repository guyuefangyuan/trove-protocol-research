# `CancelFishing` one-way no-op completion

日期：2026-09-17

## 修复内容

`CancelFishing` 现在完成已证实的 legacy transport 行为：

- 严格要求零字段、零请求体；
- 校验通过后消费请求并返回，不发送 ACK；
- 不修改库存、货币、燃料、掉落或世界状态。

## 客户端证据

IDA `0x7C3880` 构造的请求为：

```text
CancelFishing, field-count=0, body-length=0
```

对应客户端逻辑只处理本地捕鱼动画/能力状态；当前服务端没有独立的
authoritative fishing-session、捕鱼结算或取消回包模型。因此拒绝已验证的
空请求会把一个 one-way transport 请求误报为业务失败；消费它才是当前
证据支持的完整服务端行为。

## 边界

没有根据名称创建捕鱼状态、燃料扣除、奖励发放或猜测性成功回包。

## 验证

未新增或保留测试文件。

```text
gofmt -w handlers/misc.go
go vet ./server ./handlers
go build ./...
```
