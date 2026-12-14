"""Easy lesson Pydantic schemas."""

from pydantic import BaseModel, Field


class SectionBrief(BaseModel):
    """A section outline entry for lesson script planning."""

    section_index: int = Field(description="1-based section index")
    title: str = Field(description="Section title / topic")
    key_points: list[str] = Field(description="Key points to cover in this section")
    target_chars: int = Field(description="Target character count for this section")


class LessonOutline(BaseModel):
    """AI-generated outline for a lesson script, broken into sections."""

    overall_theme: str = Field(description="One-sentence summary of the lesson's core message")
    sections: list[SectionBrief] = Field(description="Ordered list of section briefs")
