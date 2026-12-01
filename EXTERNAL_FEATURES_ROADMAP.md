# External integrations - roadmap / security notes

This package is prepared for further integrations, but these are not connected or represented as implemented:
- Payment provider with signature-verified webhook and refund workflow
- GitHub import (OAuth, repository allowlist, archive size checks)
- Encrypted remote backup
- Status page/uptime metrics
- Admin analytics export
- Safe execution queue with cancellation
- Dedicated isolated execution containers
- User API tokens with scoped permissions
- Web dashboard with authentication, CSRF defense and rate limits

For public script hosting, use isolated execution (e.g. ephemeral containers with resource limits and network restrictions). Never execute user code in the bot process or unrestricted host context.
