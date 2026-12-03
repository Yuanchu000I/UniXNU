# SoftwareAES

先按[适配流程](/zh/porting/platform)准备板级输入、修改源码、接入构建并逐步验证。

通过 XNU AES 辅助函数和 IOAESAccelerator ABI 提供软件 AES-CBC。

[源码仓库](https://github.com/UniXNU/SoftwareAES).

SoftwareAES 使用所选 XNU 和 IOCryptoAcceleratorFamily 接口。

使用 `--skip-prelink` 生成的纯源码启动包不包含原始 IOCryptoAcceleratorFamily。
该阶段配置应设置 `CONFIG_XNU_NATIVE_AES=n` 和
`CONFIG_XNU_CRYPTO_BOOTSTRAP="source"`，保留源码 corecrypto。
`--skip-prelink` 本身不会关闭继承的 AES 链接开关。只有原始 kext 预链接依赖
经过核验后才能启用 NativeAES：它记录的父类元数据和方法绝对地址，在纯源码
内核中没有对应实现。

源码加密提供者必须在平台配置使用摘要函数之前完成登记。ARM 的 `ConfigureIOKit`
会通过 `generatePlatformUUID` 使用 SHA1，而 `EARLY_BOOT` 回调调度发生在之后。
在 `InitIOKit` 返回后、`ConfigureIOKit` 之前启动真实提供者，保留完整默认 POST、
加密函数登记和 PRNG 初始化。保留的后续回调应验证初始化状态，避免重复登记。
链接后核对最终打包内核的 text HMAC；主机检查不能证明实机 POST 已通过。

## 集成

组件目录记录实现范围、硬件与 OS 要求、板级依赖、源码版本、构建阶段、输出和运行时标识符。所选配置按依赖顺序运行构建命令。

```sh
./unixnu build kernel -D /path/to/device
```

[组件目录](/zh/reference/components)
