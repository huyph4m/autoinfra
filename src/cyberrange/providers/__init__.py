"""Real infrastructure providers (amendment A1).

Each provider sub-package implements the T06 adapter contract against one kind of
infrastructure. The only provider in the MVP is :mod:`cyberrange.providers.esxi` (VMware
vCenter with distributed switches). A provider is the one place allowed to talk to real
infrastructure, and only its real client does so — every test runs against an in-repo fake
of the same client protocol.
"""

from __future__ import annotations

__all__: list[str] = []
