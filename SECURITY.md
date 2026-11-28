# Security policy

Version 0.9.15 is the first public version. Security fixes target the latest
public release; earlier private development versions are unsupported. This is
a small maintainer-led project with no guaranteed response time.

## Reporting a vulnerability

Check the [repository Security tab](https://github.com/jesuserro/devxkit/security)
for an available private reporting route. If private vulnerability reporting is
enabled, use it. Otherwise, use an established private channel to the maintainer;
if none is available, open an issue requesting a private contact route without
including vulnerability details. This policy does not assert that a reporting
facility is enabled or publish a personal email address.

Do not post exploit details, credentials, database records or agent transcripts
in public issues or pull requests. Include affected versions, reproduction steps
using synthetic data, impact and a sanitized environment description in the
private report. Coordinate credential revocation or rotation with its owner;
deleting a file does not remove prior exposure.

## Operational boundaries

The CLI can invoke external tools and explicitly authorized mutating commands.
Review command help, configuration and the consumer project's authority before
running changes. Keep credentials, runtime sessions and raw diagnostic logs out
of contributions. Use minimal, redacted evidence and synthetic fixtures.
