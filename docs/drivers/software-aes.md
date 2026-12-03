# SoftwareAES

Start with the [adaptation procedure](/porting/platform) for board inputs, source changes, build integration and verification order.

Software AES-CBC through XNU AES helpers and the IOAESAccelerator ABI.

[Source repository](https://github.com/UniXNU/SoftwareAES).

SoftwareAES uses the selected XNU and IOCryptoAcceleratorFamily interfaces.

A native-only bring-up image produced with `--skip-prelink` does not contain
the original IOCryptoAcceleratorFamily. Set `CONFIG_XNU_NATIVE_AES=n` and
`CONFIG_XNU_CRYPTO_BOOTSTRAP="source"` for that profile, keeping source
corecrypto enabled. `--skip-prelink` alone does not disable the inherited AES
link flag. Enable NativeAES only with a qualified original-kext prelink
closure: its recorded absolute parent metaclass and method addresses are
not implementations in the source-only image.

The source provider must register before platform configuration consumes its digest
functions. On ARM, `generatePlatformUUID` uses SHA1 while `ConfigureIOKit` runs;
`EARLY_BOOT` dispatch occurs later. Start the real provider after `InitIOKit` and
before `ConfigureIOKit`, preserving complete default POST, crypto registration and
PRNG initialization. A retained later callback must validate initialized state
without repeating registration. Verify the final packaged text HMAC after linking;
host inspection does not establish that runtime POST passed.

## Integration

The catalog records implementation scope, hardware and OS requirements, board dependencies, revision, build stage, outputs, and runtime identifiers. The selected profile orders build commands by dependency.

```sh
./unixnu build kernel -D /path/to/device
```

[Component catalog](/reference/components)
