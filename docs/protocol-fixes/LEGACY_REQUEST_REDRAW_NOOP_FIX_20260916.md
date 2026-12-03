# Legacy `RequestRedraw` no-op boundary fix

日期：2026-09-16

## 修复内容

`RequestRedraw` 已从“仅校验 RPC 后拒绝”调整为严格的零字段、单向 presentation 请求：

- 必须使用 `RequestRedraw` RPC 名称；
- 必须没有参数；
- 校验通过后直接消费请求，不发送伪造成功/失败回包；
- 不修改玩家、库存、世界或经济状态。

## 客户端证据

IDA 反编译显示：

- `0xDCF9C0` 注册 `RequestRedraw`，回调为 `0xC09220`；
- `0xC09220` 仅执行 `*(this + 14) |= 0x1000u`，即设置 presentation dirty flag；
- 回调没有读取请求字段、持久化状态或构造服务端响应。

因此服务端不应继续把该请求当作待实现的业务事务，也不应生成 ACK。

## 验证

仅对修改后的 Go 文件执行格式化，并使用项目要求的 `go vet ./server ./handlers` 与 `go build ./...` 进行编译级验证；未新增测试文件。

