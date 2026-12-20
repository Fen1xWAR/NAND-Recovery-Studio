# Security policy

## Supported development version
The current experimental version (0.2.3) is the only version maintained.
This software is **not** a forensic-certified product. Never use irreplaceable
media for testing. T76 native raw NAND acquisition is experimental; T48 has a profile-locked experimental software SPI path; T56 raw acquisition is disabled; vendor-dump import does not claim chip ID or USB verification. A wrong chip/adapter or firmware can cause physical damage even during a read.

## Reporting vulnerabilities
Do not post sensitive acquisitions, real raw dumps, recovered documents,
credentials, personal identifiers or USB captures of real devices publicly.
Contact the repository owner privately with minimal reproducible information,
preferably a generated/synthetic fixture. If GitHub private vulnerability
reporting is enabled, use the repository's Security tab.

## Threat model and defensive measures
- Input images and profiles are untrusted; input paths must be regular files.
  Duplicate hard links and changed source files are rejected during reconstruction.
- Output files are created exclusively; existing files and dangling links are
  refused, and cleanup attempts are restricted to the identity of files created
  by the operation. Choose a trusted, private destination owned by your account.
  These checks are not a complete sandbox against a concurrently malicious
  process with write access to the destination or a hostile OS/filesystem.
- FAT filenames are sanitized, Windows reserved device names are escaped, and
  directory records, error logging, chain traversal and aggregate output are
  bounded. Recovery stops or becomes partial on corrupted metadata or limits.
  Explicit partition offsets are operator-supplied; automatic detection is
  heuristic and does not authenticate partition table checksums.
- External Btrfs and TSK adapters run without a shell or interactive input.
  Only use trusted, patched binaries and a trusted WSL distribution. They parse
  binary input outside Python; the application does not sandbox them. Use a
  dedicated non-admin VM with an isolated destination for suspicious images.
  Never mount or execute recovered content automatically. A cancellation kills
  the local child process; WSL process termination is not hardware-verified.
- The native worker uses minipro-core 0.16.0 (GPL-3.0-or-later) and exposes only probe, catalog, sample and read. Use only a trusted locally built executable and trusted compatible algorithm.xml for T76 only. It checks physical model and chip ID, size/OOB, and creates a new file. No voltage overrides or flash/erase operations. T48 uses a fixed 3.0 V DAC profile, refuses all non-matching IDs, non-empty BBM LUTs and unexpected configuration; only volatile B0 ECC/BUF writes (08/18) are permitted. No WREN, OTP, array program/erase or LUT writes. First page is read twice; this is not complete dump verification. Do not treat this as a hardware write blocker. Cancellation is cooperative; disconnect USB if the worker hangs.
- CI uses read-only repository permission, commit-pinned official actions,
  no credential persistence and no pull_request_target workflow. Dependabot
  checks updates. Tests use synthetic fixtures only.

## Public repository precautions
Do not commit recovery workspaces or real dumps. The exact bundled demo images
are reproducible from demo.py; a regression test checks their bytes.
.gitignore is a convenience, not a security boundary: check every staged
change before pushing. If a secret ever entered Git history, rotate it and
remove it from all references before public sharing.

The project has no third-party Python package dependencies. The hardening
review is not an exhaustive audit; external utilities, OS-specific paths,
USB and real-device behavior require separate testing.

## Update security
- Startup checks only public release metadata for the hardcoded repository, with system TLS, no tokens or uploads. Offline failures do not block recovery.
- Installation is user-confirmed; only strictly newer numeric versions, matching platform and exact asset URL, uploaded state and GitHub SHA-256 are accepted. Redirect hosts, transfer sizes, archive entry names/types/count and decompressed bytes are bounded. No extractall, execution of downloaded scripts before verification, arbitrary destinations, shell or administrator privileges.
- Verified archives are installed into a fresh private version directory; the launcher switches an atomically replaced pointer. The original installation, previous versions, and user data remain untouched. Existing version directories are not overwritten. A cooperative update lock prevents simultaneous updates; a stale lock requires manual recovery.
- SHA-256 from GitHub over HTTPS protects against transmission/corruption and inconsistent release files, not a compromised publisher account or local attacker with write access to the install folder. No independent code-signing key is used. Use only a trusted local app directory.
- Release publishing is confined to the post-test main-branch CI job with contents:write; test jobs are read-only. Draft release assets are verified before public activation.
