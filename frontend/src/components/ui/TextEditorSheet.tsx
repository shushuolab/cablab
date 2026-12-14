import { useId, useState } from "react";
import BottomSheet from "./BottomSheet";

export default function TextEditorSheet({
  title,
  value,
  placeholder,
  maxLength,
  onSave,
  onClose,
  className = "",
}: {
  title: string;
  value: string;
  placeholder: string;
  maxLength: number;
  onSave: (value: string) => void;
  onClose: () => void;
  className?: string;
}) {
  const id = useId();
  const [draft, setDraft] = useState(value);
  return (
    <BottomSheet
      title={title}
      onClose={onClose}
      className={className}
      footer={
        <button type="button" className="ui-form-primary" onClick={() => onSave(draft.trim())}>
          保存
        </button>
      }
    >
      <textarea
        id={id}
        aria-label={title}
        className="ui-editor-field"
        rows={4}
        value={draft}
        maxLength={maxLength}
        placeholder={placeholder}
        onChange={(e) => setDraft(e.target.value)}
      />
      <p className="ui-editor-counter">
        {draft.length}/{maxLength}
      </p>
    </BottomSheet>
  );
}
