# CyberPanel OpenLiteSpeed 2.5.7 â€” installer revision 2

The matched 2.5.7 release repairs seven WebAdmin security-setting registrations in the native configuration parser. It also makes fresh WebAdmin login requests use the validated current throttle/history policy before authentication. Unknown directives remain errors. Existing security values, authentication, CSRF protection and configuration are preserved.

This release retains the existing CyberPanel module 2.7.7 and ModSecurity 2.5.6 adapter bytes and the custom LSI ABI. Version numbers identify separate components. Do not replace just the custom core with the distribution OpenLiteSpeed package.

## Release evidence

- Four native builds: 393 unit cases, 102 CGI assertions and 28 Brotli fixtures per build.
- Ubuntu 22/24/26 and EL8/9/10 x86_64 userspaces: core/WAF plus certificate-verified HTTP/2 and HTTP/3 checks.
- Licensed acceptance: 456 feature checks, 54 fresh unlicensed checks and 48 packaged-PHP autoStart checks, with zero failures or skips. See [licensed acceptance](ols-2.5.7-candidate/LICENSED_ACCEPTANCE.md) for fixture corrections and coverage limits.
- WebAdmin: 21 verified-HTTPS behavior checks and 11 policy tests. These are protocol-level checks; they do not claim a successful browser login/save acceptance run.
- Recovery: isolated old-parser reproduction, unchanged-configuration validation, native service transaction, HTTP 200/WAF 403 and injected-start-failure rollback across all 265 affected paths.

These userspace tests do not establish a full installation/reboot or customer-server recovery on every supported host.

## Recovery for the affected 2.5.6 parser

The ordinary upgrade preflight still refuses invalid configuration. If it reports the exact affected 2.5.6 WebAdmin parser failure, use the explicit versioned recovery installer, after retaining a current backup/snapshot and arranging a maintenance window:

```sh
curl --fail --location --proto '=https' --proto-redir '=https' \
  https://cyberpanel.net/install-module-2.5.7-r2.sh -o /root/install-module-2.5.7-r2.sh
printf '%s  %s\n' \
  c1541115b4de82e4bfb15c436288367fa1395c4f3c66d0813afe4ae29c6df5ec \
  /root/install-module-2.5.7-r2.sh | sha256sum -c -
bash /root/install-module-2.5.7-r2.sh --repair-webadmin-parser
```

Run the final command only after checksum verification succeeds. Recovery validates the installed and candidate bundles in private namespaces before stopping the service, then uses the complete paired rollback transaction. It refuses unrelated errors, ABI mismatches, unknown/new warnings, changed configuration or artifact hashes, external configuration includes/symlinks, and unavailable isolation. It does not grant a module license or remove security settings.

Recovery requires Linux recursive mount isolation (`mount_setattr`, kernel 5.12+), overlayfs and the documented mount/unshare tools. Older EL8 kernels can run the EL8 runtime but cannot use this recovery path; the installer refuses them before service changes. Do not bypass that refusal.

The isolated preflight has no network. If an existing paid module requires a license-cache refresh, first run the ordinary native configuration diagnostic with normal network access so the normal validator can refresh its own cache. Do not edit or fabricate license/cache files or ignore a license-network error. An absent license is separately tested with the module enabled and retains the expected disabled-feature warning.

After successful repair, verify the native configuration check, service status and normal/WAF traffic before retrying the ordinary CyberPanel upgrade. Customer-server completion still requires that host's retest.

## Installer revision 2

Use filenames ending `2.5.7-r2` for the shared installer and cPanel/Plesk/standalone packages. Revision 1's driver retained the older numeric downgrade ceiling and could refuse a same-version reinstall. Revision 2 accepts 2.5.7 while still rejecting newer releases before commands or bundle mutation. Core, module, WAF and security-assets bytes are unchanged by this installer correction. Previously published versioned files remain immutable.

[Installer revision 2 manifest](https://cyberpanel.net/openlitespeed-2.5.7-r2-manifest.json) Â· [Revision 2 validation](https://cyberpanel.net/openlitespeed-2.5.7-r2-validation.json) Â· [Core/source manifest](https://cyberpanel.net/openlitespeed-2.5.7-manifest.json) Â· [Source archive](https://cyberpanel.net/openlitespeed-2.5.7-source.tar.gz)

The source archive SHA-256 is `99b5b9886d52281f5cc90d5925ba29b896c463ab2ea8b9f76368a7ae479d36ee`; it contains the exact parser, WebAdmin application, tests and build provenance and excludes licensed module source. Security assets SHA-256: `1a7720d214a6030a13efee45c6f46afd5fe3b373f4b78e5a824d23278d18cad0`.

## CyberPanel OWASP CRS recovery

On Ubuntu 22.04, 24.04, and 26.04 and on AlmaLinux 9.8, the stock OpenLiteSpeed recovery path accepts CyberPanel's bundled OWASP CRS 3.3.2 when the rules are stored in their original include files. It checks the rule and data files before installing the paired core and WAF and preserves the existing configuration. The installer and normal upgrade use the same updated binaries for those native artifact families.

The updated core handles valid multiline module configuration without a fixed-size parameter buffer. It rejects an invalid module configuration safely. ModSecurity applies the first successfully loaded engine setting at the site's own scope and preserves an explicit monitor-only or disabled mode.

[GitHub issue #1989](https://github.com/usmannasir/cyberpanel/issues/1989) · [Corresponding source and build recipes](https://cyberpanel.net/openlitespeed-2.5.7-crs-scopes-source.tar.gz)

## Quoted inline method policy in stock recovery

CRS stock recovery R8 preserves quoted inline modsecurity_rules blocks,
including a vhost's phase-one SecAction setting tx.allowed_methods.
The recovery inspector accepts the static method assignment together with
id, phase:1, nolog, pass, and t:none. It does not rewrite the rule,
change the allowed methods, remove CRS includes, or disable ModSecurity.

Matching quote delimiters, literal method names and complete parameter names
are required. Dynamic assignments, additional actions, ambiguous quoting and
external dependencies remain unsupported. The native isolated configuration
check still validates the complete rule graph before the service transaction.
Keep a snapshot and use the exact checksum-pinned wrapper supplied by the
upgrade preflight. Do not substitute an older recovery revision or bypass its
checks when recovery refuses a configuration.

The versioned recovery helper is maintained in
install/olsRecoveryPreflight.py; its focused regression tests are
install/test_ols_recovery_inline.py. Release and customer verification are
recorded separately.

## Post-quantum key exchange cores (December 2026)

The 2.5.7 cores below are the same sources and patches as the cores they
replace, rebuilt against BoringSSL `8b43ff0f72137b31b23d482f0b2344186d797b03`,
which adds the X25519MLKEM768 key exchange for TLS 1.3 and HTTP/3. The
CyberPanel module 2.7.7 and ModSecurity bytes are unchanged. Ubuntu 22.04
gets `openlitespeed-2.5.7-jammy-pq-x86_64-ubuntu`, the same rebuild of its own
`jammy-r1` core; it enforces the same stock recovery policy, and servers with
that policy accept either of the two Jammy cores.

| Core | SHA-256 |
|---|---|
| [openlitespeed-2.5.7-pq-x86_64-rhel8](https://cyberpanel.net/openlitespeed-2.5.7-pq-x86_64-rhel8) | `eae983e9f4e5aa0535687a30e9714d2d337b21308e14b30b62975b0133292aa9` |
| [openlitespeed-2.5.7-crs-scopes-pq-x86_64-rhel9](https://cyberpanel.net/openlitespeed-2.5.7-crs-scopes-pq-x86_64-rhel9) | `d31b655414891f19dfe42aa5d332432ef60b9cf31a3aad2c01b47c3440e26052` |
| [openlitespeed-2.5.7-pq-x86_64-rhel10](https://cyberpanel.net/openlitespeed-2.5.7-pq-x86_64-rhel10) | `840abf736ab4f76879595c1861fa025cc7e5a515f9f78ce6fcd775f83a45e880` |
| [openlitespeed-2.5.7-crs-scopes-pq-x86_64-ubuntu](https://cyberpanel.net/openlitespeed-2.5.7-crs-scopes-pq-x86_64-ubuntu) (Ubuntu 24.04 and 26.04) | `404fcb6dfd57a203d29991025dbe775fec3698e94d62170ee90bb479ad527d2b` |
| [openlitespeed-2.5.7-jammy-pq-x86_64-ubuntu](https://cyberpanel.net/openlitespeed-2.5.7-jammy-pq-x86_64-ubuntu) (Ubuntu 22.04) | `3cf1fa648c024f472e0c646544794a9d1b34dc44c7ed56697c1a4bd33ff7fa36` |

[Corresponding source and build recipe](https://cyberpanel.net/openlitespeed-2.5.7-pq-source.tar.gz),
SHA-256 `57f1ef40202d70be01a1974b7c6704218157df8e38eee2d52ee8de24c266ae19`.

## Module 2.7.8 (December 2026)

Module 2.7.7 asked the licence service from inside requests. On a server with
a licence file (`/usr/local/lsws/cyberpanel_ols.license`) whose licence service
could not be reached, the time of the failed check was not kept, so every
request asked again, up to seven times ten seconds, in the worker that serves
all visitors: websites stopped answering. Servers without a licence file never
contact the service and were not affected.

Module 2.7.8 checks the licence in the background, in a short-lived process of
its own, and a request only reads the last known answer. A valid answer is kept
for seven days while the service cannot be reached. A server start waits for
the service at most five seconds, and only when there is no usable answer from
before. Brute-force protection with the `throttle` action answers 429 with
`Retry-After` at once instead of waiting in the worker.

The module is built from `cyberpanel_ols` 2.7.8 against the same core headers
as 2.7.7 (`ls.h` SHA-256
`a969e1bacc9eb842bd88f476654d1c849604b2dfd087656fd701523a123344cc`). Cores and
ModSecurity bytes are unchanged. The unchanged 2.7.7 source, rebuilt the same
way, gives the code and data of the published 2.7.7 files on all four
platforms, so the files below differ from them by this change only.

| Module | SHA-256 |
|---|---|
| [cyberpanel_ols-2.7.8-x86_64-rhel8.so](https://cyberpanel.net/cyberpanel_ols-2.7.8-x86_64-rhel8.so) | `a4495c80084c438d9b5f1d2d4d2d537ba66b8b943d872078a14f85a3f95cc80e` |
| [cyberpanel_ols-2.7.8-x86_64-rhel9.so](https://cyberpanel.net/cyberpanel_ols-2.7.8-x86_64-rhel9.so) | `1f0496d2f215b17bd112bf0726b3b46bdcca5c18bf7c60a6b51fb864b0d881ff` |
| [cyberpanel_ols-2.7.8-x86_64-rhel10.so](https://cyberpanel.net/cyberpanel_ols-2.7.8-x86_64-rhel10.so) | `9c1618427656ff4cb8054ca6e5e71797dc56ad862e22f339afc287006441e389` |
| [cyberpanel_ols-2.7.8-x86_64-ubuntu.so](https://cyberpanel.net/cyberpanel_ols-2.7.8-x86_64-ubuntu.so) (Ubuntu 22.04, 24.04 and 26.04) | `fbaed61e46f327e98d78c58e58bf0ee1abed7cf7f4863ac884de033536ddcc7f` |

An upgrade replaces the module in the same transaction as before: the previous
files are kept, the configuration is tested with the new set, and a failure
puts the previous set back. On Ubuntu 22.04 servers with the stock recovery
policy, the post-quantum Jammy core with module 2.7.8 is the third accepted
bundle (`RECOVERED_JAMMY_BUNDLES` in `plogical/olsServiceControl.py`).

The published recovery tools for a vendor core beside the module
(`install-module-2.5.7-jammy-r1.sh`, `ols-stock-classifier-2.5.7-jammy-r1.py`)
and `STOCK_PROFILES` in `plogical/olsStockClassifier.py` still describe module
2.7.7, the state they repair. A vendor core beside module 2.7.8 is repaired by
an ordinary upgrade, which does not depend on the module version.

## Core 2.5.8 and ModSecurity 3.0.18 (December 2026)

Core 2.5.8 is the 2.5.7 core merged with the upstream OpenLiteSpeed 1.9.5
release, which holds upstream's HTTP/2, HTTP/3 and LSAPI security fixes, and
with the HTTP/3 library lsquic 4.12.1. BoringSSL with the X25519MLKEM768 key
exchange, every other dependency and the module interface (`include/ls.h`) are
unchanged, so module 2.7.8 is used as it is. zstd support is switched off at
build time; no new library is needed.

| Core | SHA-256 |
|---|---|
| [openlitespeed-2.5.8-x86_64-rhel8](https://cyberpanel.net/openlitespeed-2.5.8-x86_64-rhel8) | `7e4e05830ee934a75ae03234aa00f7730512cd0e51b2a47e234cf95824898341` |
| [openlitespeed-2.5.8-crs-scopes-x86_64-rhel9](https://cyberpanel.net/openlitespeed-2.5.8-crs-scopes-x86_64-rhel9) | `5939c7e1be46f875158e8a2aad70f3e4ceed17872eb2a891c9c703deade0fb43` |
| [openlitespeed-2.5.8-x86_64-rhel10](https://cyberpanel.net/openlitespeed-2.5.8-x86_64-rhel10) | `5ca855133e96f1fd1062939c9d97686e431a137e4fd22a901bfecb0546510e45` |
| [openlitespeed-2.5.8-crs-scopes-x86_64-ubuntu](https://cyberpanel.net/openlitespeed-2.5.8-crs-scopes-x86_64-ubuntu) (Ubuntu 24.04 and 26.04) | `f2f20c9bd50bc24dc241a78461f02118eb14cbd171f93236e5f4fa936be0129f` |
| [openlitespeed-2.5.8-jammy-x86_64-ubuntu](https://cyberpanel.net/openlitespeed-2.5.8-jammy-x86_64-ubuntu) (Ubuntu 22.04) | `348fe4e7f962556270eece2e7e4657e8dbb2608e729f814d2a28087788ad019d` |

ModSecurity 3.0.18 is the official upstream release of 14 December 2026 with
the same OpenLiteSpeed connector and the same CyberPanel patches as the 3.0.17
modules. Two independent builds gave byte-identical files.

| ModSecurity module | SHA-256 |
|---|---|
| [mod_security-3.0.18-x86_64-rhel8.so](https://cyberpanel.net/mod_security-3.0.18-x86_64-rhel8.so) | `334031c8ff71b8e4a0a33a0adcacce78e26ee2e306ba1141ee28e675c1808382` |
| [mod_security-3.0.18-crs-x86_64-rhel9.so](https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-rhel9.so) | `80d5bf95560f611600a39740309ecebbe63516a3d4d44108ebdbc91de864f070` |
| [mod_security-3.0.18-x86_64-rhel10.so](https://cyberpanel.net/mod_security-3.0.18-x86_64-rhel10.so) | `35df338c6084034c50433310df277f954cf7d85052b04121e996d9f4ef804e67` |
| [mod_security-3.0.18-crs-x86_64-ubuntu.so](https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-ubuntu.so) (Ubuntu 22.04 and 24.04) | `a4e65b63574dd18dc59f8ea7a5e2247edcd0ec2f603415b00ab3f7216c6f6f37` |
| [mod_security-3.0.18-crs-x86_64-ubuntu26.so](https://cyberpanel.net/mod_security-3.0.18-crs-x86_64-ubuntu26.so) (Ubuntu 26.04) | `c1b3b8f6ec1f6f4444496407d8bee8ae3a06db4f852e21e2c2010becf3d44164` |

[Corresponding source and build recipes](https://cyberpanel.net/openlitespeed-2.5.8-source.tar.gz),
SHA-256 `fce5375268746c0d4eff815790de54d19bc0701beb20a8ef01656d11ccfd6057`.

An upgrade replaces core, module and ModSecurity in one transaction as before:
the previous files are kept, the configuration is tested with the new set, and
a failure puts the previous set back. The 2.5.7 cores and the 3.0.17 modules
stay published under their own names. On Ubuntu 22.04,
`openlitespeed-2.5.8-jammy-x86_64-ubuntu` enforces the same stock recovery
policy as the two 2.5.7 Jammy cores, and a server with that policy accepts any
of the three (`RECOVERED_JAMMY_BUNDLES` in `plogical/olsServiceControl.py`).

With core 2.5.8 a PHP socket that a virtual host names as
`UDS://tmp/lshttpd/<user>.sock` is created under `/usr/local/lsws/extapp-sock/`.
The virtual host files are not changed, and the 2.5.7 core creates it in
`/tmp/lshttpd/` again.

The LiteSpeed package 1.9.6 starts its workers under a new account, `lswrkr`
(`workerUser` in `httpd_config.conf`), and leaves the swap folders under
`/tmp/lshttpd/swap` to it. The CyberPanel cores do not use that setting and
run their workers as the configured `user`, so the installer and every upgrade
give those folders back to that user (`plogical/olsSwapRepair.py`).
