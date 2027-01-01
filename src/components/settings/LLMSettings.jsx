import { useEffect, useRef, useState } from "react";
import { Eye, EyeOff, Loader2 } from "lucide-react";
import { Button, IconButton } from "../ui/Button";
import { Field, TextInput } from "../ui/Field";
import { Notice } from "../ui/Notice";
import { ModelPicker } from "./ModelPicker";

const cleanUrl = (url) => (url || "").trim().replace(/\/+$/, "");

/** Endpoint, token and model used to answer chat questions. Stored in this browser only. */
export function LLMSettings({ llm }) {
  const { llmUrl, llmToken, model, models, modelsLoading, testResult, fetchModels } = llm;
  const [url, setUrl] = useState(llmUrl);
  const [token, setToken] = useState(llmToken);
  const [showToken, setShowToken] = useState(false);
  const [saved, setSaved] = useState(false);
  const fetchedRef = useRef(false);

  useEffect(() => { setUrl(llmUrl); }, [llmUrl]);
  useEffect(() => { setToken(llmToken); }, [llmToken]);

  // Load the model list once if credentials are already saved.
  useEffect(() => {
    if (llmUrl && llmToken && !models.length && !fetchedRef.current) {
      fetchedRef.current = true;
      fetchModels(llmUrl, llmToken);
    }
  }, [fetchModels, llmUrl, llmToken, models.length]);

  const refreshModels = () => {
    if (url && token) fetchModels(cleanUrl(url), token);
  };

  const handleSave = (e) => {
    e.preventDefault();
    llm.save(url, token);
    setSaved(true);
    refreshModels();
  };

  const handleTest = () => {
    llm.save(url, token);
    llm.test(cleanUrl(url), token);
  };

  const edit = (setter) => (e) => { setter(e.target.value); setSaved(false); };
  const connected = testResult.startsWith("Connected");

  return (
    <form onSubmit={handleSave} className="max-w-[560px] space-y-4">
      <Field label="LLM URL" hint="An OpenAI-compatible chat completions endpoint. Calls are relayed through the pod.">
        {(id) => <TextInput id={id} mono value={url} onChange={edit(setUrl)} onBlur={refreshModels}
          placeholder="https://your-llm-host/v1/chat/completions" autoComplete="off" spellCheck={false} />}
      </Field>

      <Field label="API token">
        {(id) => (
          <div className="relative">
            <TextInput id={id} mono type={showToken ? "text" : "password"} value={token} onChange={edit(setToken)}
              onBlur={refreshModels} placeholder="sk-…" autoComplete="off" spellCheck={false} className="pr-9" />
            <IconButton icon={showToken ? EyeOff : Eye} label={showToken ? "Hide token" : "Show token"}
              aria-pressed={showToken} onClick={() => setShowToken(!showToken)}
              className="absolute top-0.5 right-0.5" />
          </div>
        )}
      </Field>

      <Field label={<>
        Model
        {models.length > 0 && <span className="ml-1.5 font-normal text-subtle">{models.length} available</span>}
        {modelsLoading && <Loader2 size={11} className="inline ml-1.5 animate-spin" aria-label="Loading models" />}
      </>}>
        {(id) => models.length > 0
          ? <ModelPicker id={id} models={models} model={model} onSelect={llm.selectModel} />
          : <TextInput id={id} mono value={model} onChange={(e) => llm.selectModel(e.target.value)}
              placeholder="Qwen/Qwen3.6-27B-FP8" autoComplete="off" spellCheck={false} />}
      </Field>

      <div className="flex flex-wrap items-center gap-2 pt-1">
        <Button type="submit" variant="primary">Save</Button>
        <Button disabled={!url} onClick={handleTest}>Test connection</Button>
        {saved && !testResult && <span className="text-xs text-muted" role="status">Saved in this browser.</span>}
      </div>
      {testResult && <Notice tone={connected ? "success" : "error"}>{testResult}</Notice>}
    </form>
  );
}
