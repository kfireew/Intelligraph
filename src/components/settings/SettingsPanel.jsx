import { PageHeader, Section } from "../ui/Section";
import { LLMSettings } from "./LLMSettings";
import { TuningSettings } from "./TuningSettings";

export function SettingsPanel({ llm }) {
  return (
    <div className="flex-1 min-h-0 overflow-y-auto">
      <div className="max-w-[820px] px-8 py-7">
        <PageHeader title="Settings">
          These settings are saved in this browser and apply to every project.
        </PageHeader>
        <Section title="Model connection"
          description="The model that answers chat questions. It receives a compact evidence pack from the code index, not whole files.">
          <LLMSettings llm={llm} />
        </Section>
        <Section title="Answer tuning"
          description="How much evidence the model is given and how long it may take to answer. Smaller values suit models with a small context window.">
          <TuningSettings />
        </Section>
      </div>
    </div>
  );
}
