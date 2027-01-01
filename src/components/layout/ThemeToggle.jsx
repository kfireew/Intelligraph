import { Moon, Sun } from "lucide-react";
import { IconButton } from "../ui/Button";

export function ThemeToggle({ theme, onToggle }) {
  const next = theme === "dark" ? "light" : "dark";
  return <IconButton icon={theme === "dark" ? Sun : Moon} label={`Switch to ${next} theme`} onClick={onToggle} />;
}
