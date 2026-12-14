import type { FC } from "react";
import PageHeader from "@/components/PageHeader";
import MascotArt from "@/components/home/MascotArt";
import { useMascotStore } from "@/stores/mascot";
import { useToastStore } from "@/stores/toast";
import { MASCOTS, type MascotId } from "@/types/mascot";

const MascotSettings: FC = () => {
  const selected = useMascotStore((state) => state.selected);
  const setSelected = useMascotStore((state) => state.setSelected);
  const showToast = useToastStore((state) => state.showToast);
  const current = MASCOTS.find((mascot) => mascot.id === selected)!;

  const handleSelect = (id: MascotId) => {
    if (!setSelected(id)) showToast("保存失败，请重试");
  };

  return (
    <div className="page mascot-settings">
      <PageHeader title="虚拟形象" />
      <section className="mascot-preview" aria-label="当前形象预览">
        <div className="mascot-preview-stage" key={selected}>
          <button type="button" className="home-mascot-hit" aria-label="按住预览形象动作">
            <MascotArt variant={selected} />
          </button>
        </div>
        <h2 aria-live="polite">{current.name}</h2>
        <p>{current.description}</p>
      </section>
      <fieldset className="mascot-options">
        <legend>选择形象</legend>
        {MASCOTS.map((mascot) => (
          <label
            key={mascot.id}
            className={`mascot-option${selected === mascot.id ? " mascot-option--selected" : ""}`}
          >
            <span className="mascot-option-art" aria-hidden="true">
              <MascotArt variant={mascot.id} />
            </span>
            <span className="mascot-option-copy">
              <span className="mascot-option-name">{mascot.name}</span>
              <span className="mascot-option-description">{mascot.description}</span>
            </span>
            <input
              type="radio"
              name="mascot"
              value={mascot.id}
              checked={selected === mascot.id}
              onChange={() => handleSelect(mascot.id)}
              aria-label={mascot.name}
            />
          </label>
        ))}
      </fieldset>
    </div>
  );
};

export default MascotSettings;
