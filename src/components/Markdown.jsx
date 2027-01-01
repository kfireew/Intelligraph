import { memo } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { CodeBlock } from "./ui/CodeBlock";

const REMARK_PLUGINS = [remarkGfm];

function textOf(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  return textOf(node.props?.children);
}

function Pre({ children }) {
  const child = Array.isArray(children) ? children[0] : children;
  const language = /language-([\w+-]+)/.exec(child?.props?.className || "")?.[1];
  return <CodeBlock code={textOf(children).replace(/\n$/, "")} label={language} className="my-3" />;
}

function Table({ children }) {
  return (
    <div className="my-4 overflow-x-auto rounded-md border border-border">
      <table>{children}</table>
    </div>
  );
}

function isExternal(href) {
  return /^[a-z][a-z0-9+.-]*:/i.test(href) || href.startsWith("//");
}

/**
 * Markdown with tables, fenced code with a copy button, and safe links.
 * `onLinkClick(href)` receives relative links (the docs browser uses it to move between pages);
 * external links open in a new tab.
 */
export const Markdown = memo(function Markdown({ children, onLinkClick }) {
  const components = {
    pre: Pre,
    table: Table,
    a({ href = "", children: label }) {
      if (isExternal(href)) {
        return <a href={href} target="_blank" rel="noreferrer noopener">{label}</a>;
      }
      return (
        <a href={href} onClick={(e) => {
          if (href.startsWith("#")) return;
          e.preventDefault();
          onLinkClick?.(href);
        }}>{label}</a>
      );
    },
  };

  return (
    <div className="markdown">
      <ReactMarkdown remarkPlugins={REMARK_PLUGINS} components={components}>{children}</ReactMarkdown>
    </div>
  );
});
