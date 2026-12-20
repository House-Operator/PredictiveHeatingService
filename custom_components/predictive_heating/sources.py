"""Values that come from an entity, from a weather entity or from a template."""

from __future__ import annotations

from homeassistant.core import HomeAssistant, valid_entity_id
from homeassistant.exceptions import TemplateError
from homeassistant.helpers.template import Template

UNKNOWN_TEXT = ("unavailable", "unknown", "none", "")
TRUE_TEXT = ("true", "on", "yes", "1")


def is_template(value: object) -> bool:
    """A value is a template when it contains Jinja delimiters; anything else is an entity id."""
    return isinstance(value, str) and ("{{" in value or "{%" in value)


def validate_source(hass: HomeAssistant, value: object) -> str | None:
    """The error key for a value typed into an "entity or template" field, None when it is fine."""
    if value in (None, ""):
        return None
    text = str(value).strip()
    if is_template(text):
        try:
            Template(text, hass).ensure_valid()
        except TemplateError:
            return "invalid_template"
        return None
    return None if valid_entity_id(text) else "invalid_source"


class TemplateReader:
    """Renders templates with a cache, never raises."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._cache: dict[str, Template] = {}
        self.errors: dict[str, str] = {}

    def text(self, spec: str) -> str | None:
        template = self._cache.get(spec)
        if template is None:
            template = self._cache[spec] = Template(spec, self._hass)
        try:
            result = str(template.async_render(parse_result=False)).strip()
        except TemplateError as err:
            self.errors[spec] = str(err)
            return None
        self.errors.pop(spec, None)
        return None if result.lower() in UNKNOWN_TEXT else result


def to_celsius(value: float, unit: object) -> float:
    if isinstance(unit, str) and unit.strip().upper() in ("°F", "F"):
        return (value - 32.0) / 1.8
    return value
