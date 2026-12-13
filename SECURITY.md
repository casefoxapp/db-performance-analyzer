# Security policy

## Supported versions

Security fixes go into the latest release. Please update before reporting a problem.

| Version | Supported |
|---------|-----------|
| 0.4.x   | yes       |
| < 0.4   | no        |

## Reporting a vulnerability

Please **don't open a public issue** for a security problem. Use GitHub's private reporting instead: open the repository's
**Security** tab and select **Report a vulnerability**.

Include the version, how to reproduce the problem, and what an attacker could do with it. We aim to answer within a few working
days and will keep you informed until it is fixed. We're happy to credit you in the release notes.

## How the app protects your databases

- Monitoring accounts only need read-only permissions, and the app only runs read-only statements on monitored servers.
- Database passwords, API keys, SMTP passwords and SMS tokens are stored encrypted in the app's own database. The encryption
  key is generated on first start (or set with `APP_SECRET_KEY`) and kept in the data volume.
- Only normalized query text is ever sent to an AI provider, and only when you turn that on.
- The container runs as a non-root user.
- Viewer accounts can't change anything; API tokens can only post release markers.

Put the app behind HTTPS (a reverse proxy) when it is reachable from outside your own network.
