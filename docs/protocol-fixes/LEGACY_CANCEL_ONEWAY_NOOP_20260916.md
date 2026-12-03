# `Cancel` one-way no-op completion

日期：2026-09-16

## 修复内容

`Cancel` 现在完成已证实的 legacy transport 行为：

- 严格要求零字段、零请求体；
- 校验通过后消费请求，不发送 ACK；
- 不修改玩家、库存、经济、世界或交易状态。

## 客户端证据

IDA `0xA4A290` 构造的请求体为空，并在发送前清理客户端本地交互标志。
当前服务端没有与该 legacy 名称对应的权威可取消操作或成功/失败回包
协议。已验证的空请求应按 one-way transport 消费，而不是被通用错误路径
误报为业务失败。

## 边界

不根据名称创建取消状态机，也不发送猜测性的取消结果、奖励或回滚。

## 验证

未新增或保留测试文件。

```text
gofmt -w handlers/extended.go
go vet ./server ./handlers
go build ./...
```
