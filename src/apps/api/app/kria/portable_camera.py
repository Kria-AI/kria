"""Bounded source-camera program evaluated on the output clock."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator


class CameraPulse(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    id: str = Field(min_length=1, max_length=160)
    start: float = Field(ge=0, le=1800)
    end: float = Field(gt=0, le=1800)
    intensity: float = Field(ge=0, le=0.08)
    # KRI-1997: unset = the original pulse. "ease_in_hold" pushes in, holds and eases out
    # (`camera_effects.camera_effect_amount`). Omitted when unset, so a pulse keeps its digest
    # and still decodes on a build from before the field.
    easing: Literal["ease_in_hold"] | None = None

    @model_serializer(mode="wrap")
    def omit_default_easing(self, handler):
        payload = handler(self)
        if self.easing is None:
            payload.pop("easing", None)
        return payload

    @model_validator(mode="after")
    def valid_window(self):
        if self.end <= self.start:
            raise ValueError("camera pulse must have positive duration")
        return self
