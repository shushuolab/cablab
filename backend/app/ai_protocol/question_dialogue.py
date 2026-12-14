"""Shared dialogue contract for generation and public question responses."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

MascotId = Literal["fold", "glyph", "hollow"]


class DialogueParticipant(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    id: MascotId = Field(
        description="Unique mascot identifier for this fictional participant. Messages reference this ID as their speaker."
    )
    name: str = Field(
        min_length=1,
        max_length=12,
        description="Short distinct Chinese display name, without correct/incorrect or expert/student answer cues.",
    )


class DialogueMessage(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    speaker: MascotId = Field(description="ID of a declared participant speaking this message.")
    text: str = Field(
        min_length=1,
        max_length=140,
        description="Chinese discussion message giving scenario evidence or reasoning, without speaker prefixes, markup, filler greetings or a revealed verdict.",
    )


class QuestionDialogue(BaseModel):
    participants: list[DialogueParticipant] = Field(
        min_length=1,
        max_length=3,
        description="One to three distinct fictional participants, each of whom must speak.",
    )
    messages: list[DialogueMessage] = Field(
        min_length=3,
        max_length=6,
        description="Three to six messages in reading order; at most 600 Chinese characters total. Provide the scenario without explaining the correct answer.",
    )

    @model_validator(mode="after")
    def validate_speakers(self) -> "QuestionDialogue":
        ids = [p.id for p in self.participants]
        names = [p.name for p in self.participants]
        if len(set(ids)) != len(ids) or len(set(names)) != len(names):
            raise ValueError("Dialogue participants must have unique ids and names")
        if {m.speaker for m in self.messages} != set(ids):
            raise ValueError("Every speaker must be declared and every participant must speak")
        if sum(len(m.text) for m in self.messages) > 600:
            raise ValueError("Keep the complete dialogue within 600 characters")
        return self
