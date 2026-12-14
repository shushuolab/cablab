import type { MaterialReference } from "@/components/common/chatAttachmentContext";

/** Send the exact quote shown to the user; an oversized quote must be edited explicitly. */
export function materialReferencePrefix(reference?: MaterialReference | null): string {
  return reference?.intent === "discuss"
    ? `关于《${reference.title}》：\n${reference.text}\n\n`
    : "";
}
