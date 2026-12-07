"""Template mapping: a definition's image reference -> an approved vCenter template (T57).

A definition names its machine image as a reference (the VM definition's ``template``
parameter, a container definition's ``image`` and ``tag``). The site's approved templates are
the only thing a reference can resolve to. Resolution is exact and fails closed: a reference
that matches no approved template, or more than one, is refused with ``template_not_found``;
nothing is guessed, and nothing outside the site's template locations is ever offered.

Matching order: an owner-configured alias; the reference itself; for ``name:version`` the
bare ``name``; for a bare ``name`` the single template named ``name:<version>``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from cyberrange.adapters import AdapterRejectedError, ProviderResource
from cyberrange.domain import NotFoundError
from cyberrange.providers.esxi.client import VSphereClient
from cyberrange.providers.esxi.manifests import TEMPLATE_NOT_FOUND

if TYPE_CHECKING:
    from cyberrange.compiler import DefinitionBinding


def image_reference(binding: DefinitionBinding) -> str | None:
    """The image reference a definition's validated parameters carry, if any."""
    parameters = binding.parameters
    template = parameters.get("template")
    if isinstance(template, str) and template:
        return template
    image = parameters.get("image")
    if isinstance(image, str) and image:
        tag = parameters.get("tag")
        return f"{image}:{tag}" if isinstance(tag, str) and tag else image
    return None


class TemplateMap:
    def __init__(self, client: VSphereClient, aliases: Mapping[str, str] | None = None) -> None:
        self._client = client
        self._aliases = dict(aliases or {})

    def _approved(self) -> dict[str, ProviderResource]:
        return {r.name: r for r in self._client.inventory() if r.kind == "template"}

    def resolve(self, reference: str) -> ProviderResource:
        approved = self._approved()
        candidates = [self._aliases.get(reference, reference)]
        if ":" in reference:
            candidates.append(reference.split(":", 1)[0])
        for name in candidates:
            if name in approved:
                return self._client.find_template(name)
        if ":" not in reference:
            versions = sorted(n for n in approved if n.startswith(reference + ":"))
            if len(versions) == 1:
                return self._client.find_template(versions[0])
        raise AdapterRejectedError(
            "the image reference matches no approved template at this site",
            code=TEMPLATE_NOT_FOUND,
            details={"reference": reference},
        )

    def for_binding(self, binding: DefinitionBinding) -> ProviderResource:
        reference = image_reference(binding)
        if reference is None:
            raise AdapterRejectedError(
                "the definition names no machine image to map to a template",
                code=TEMPLATE_NOT_FOUND,
                details={"node": binding.node},
            )
        try:
            return self.resolve(reference)
        except NotFoundError as exc:  # raced with an un-approval
            raise AdapterRejectedError(
                "the template is not an approved template at this site",
                code=TEMPLATE_NOT_FOUND,
                details={"reference": reference},
            ) from exc
