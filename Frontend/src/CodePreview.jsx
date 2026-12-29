import { useMemo } from "react";
import hljs from "highlight.js/lib/core";
import bash from "highlight.js/lib/languages/bash";
import java from "highlight.js/lib/languages/java";
import javascript from "highlight.js/lib/languages/javascript";
import json from "highlight.js/lib/languages/json";
import powershell from "highlight.js/lib/languages/powershell";
import python from "highlight.js/lib/languages/python";
import sql from "highlight.js/lib/languages/sql";
import xml from "highlight.js/lib/languages/xml";

Object.entries({ bash, java, javascript, json, powershell, python, sql, xml }).forEach(([name, language]) =>
  hljs.registerLanguage(name, language),
);

const EXTENSIONS = {
  sql: ["sql", "pkb", "pks", "pkg", "pls", "plb", "prc", "fnc", "trg"],
  bash: ["sh", "ksh", "bash"],
  xml: ["xml", "html", "htm"],
  java: ["java"],
  javascript: ["js"],
  python: ["py"],
  json: ["json"],
  powershell: ["ps1"],
};

function languageOf(fileName) {
  const extension = fileName.split(".").pop().toLowerCase();
  return Object.keys(EXTENSIONS).find((language) => EXTENSIONS[language].includes(extension));
}

// Splits highlighted HTML into lines, closing and reopening the spans that cross a line break.
function toLines(html) {
  const open = [];
  return html.split("\n").map((line) => {
    const start = open.join("");
    for (const [tag] of line.matchAll(/<span[^>]*>|<\/span>/g)) {
      if (tag === "</span>") open.pop();
      else open.push(tag);
    }
    return start + line + "</span>".repeat(open.length);
  });
}

// The text of a file. Code gets colours and line numbers. highlight.js escapes the text, so its HTML is safe to use.
export default function CodePreview({ text, fileName }) {
  const language = languageOf(fileName);
  const lines = useMemo(
    () => (language ? toLines(hljs.highlight(text, { language, ignoreIllegals: true }).value) : null),
    [text, language],
  );
  return (
    <div className="code-view" role="region" aria-label="File contents" tabIndex={0}>
      {lines
        ? lines.map((line, i) => (
            <div className="code-line" key={i}>
              <span className="code-number" aria-hidden="true">
                {i + 1}
              </span>
              <span className="code-text" dangerouslySetInnerHTML={{ __html: line || " " }} />
            </div>
          ))
        : text}
    </div>
  );
}
