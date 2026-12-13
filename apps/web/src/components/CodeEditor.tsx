import { autocompletion, closeBrackets, closeBracketsKeymap, completionKeymap } from "@codemirror/autocomplete";
import { defaultKeymap, history, historyKeymap, indentWithTab, toggleComment } from "@codemirror/commands";
import { PostgreSQL, sql, type SQLNamespace } from "@codemirror/lang-sql";
import { bracketMatching, HighlightStyle, indentOnInput, syntaxHighlighting } from "@codemirror/language";
import { Compartment, EditorState, Prec } from "@codemirror/state";
import {
  drawSelection,
  EditorView,
  highlightActiveLine,
  highlightActiveLineGutter,
  keymap,
  lineNumbers,
  placeholder as cmPlaceholder,
} from "@codemirror/view";
import { tags as t } from "@lezer/highlight";
import { forwardRef, useEffect, useImperativeHandle, useRef } from "react";

export interface CodeEditorHandle {
  /** The selected text if any, otherwise the whole document. */
  getRunnableText: () => string;
  getText: () => string;
  setText: (text: string) => void;
  insert: (text: string) => void;
  focus: () => void;
}

// Colours reference CSS variables so both themes are driven by the design tokens.
const highlight = HighlightStyle.define([
  { tag: [t.keyword, t.operatorKeyword, t.modifier], color: "var(--code-keyword)", fontWeight: "600" },
  { tag: [t.string, t.special(t.string)], color: "var(--code-string)" },
  { tag: [t.number, t.bool, t.null], color: "var(--code-number)" },
  { tag: [t.comment, t.lineComment, t.blockComment], color: "var(--code-comment)", fontStyle: "italic" },
  { tag: [t.typeName, t.standard(t.name)], color: "var(--code-type)" },
  { tag: [t.operator, t.punctuation], color: "var(--fg-muted)" },
  { tag: [t.special(t.name), t.propertyName], color: "var(--code-name)" },
]);

const baseTheme = EditorView.theme({
  "&": { height: "100%", fontSize: "13px", backgroundColor: "var(--bg-input)", color: "var(--fg)" },
  ".cm-scroller": { fontFamily: "var(--font-mono)", lineHeight: "1.55" },
  ".cm-content": { caretColor: "var(--accent)", padding: "8px 0" },
  ".cm-gutters": { backgroundColor: "var(--bg-subtle)", color: "var(--fg-faint)", borderRight: "1px solid var(--border)" },
  ".cm-activeLine": { backgroundColor: "var(--code-active-line)" },
  ".cm-activeLineGutter": { backgroundColor: "var(--code-active-line)", color: "var(--fg-muted)" },
  "&.cm-focused": { outline: "none" },
  "&.cm-focused .cm-selectionBackground, .cm-selectionBackground, ::selection": { backgroundColor: "var(--code-selection) !important" },
  ".cm-cursor": { borderLeftColor: "var(--accent)" },
  ".cm-tooltip": { backgroundColor: "var(--bg-elev)", border: "1px solid var(--border)", color: "var(--fg)", borderRadius: "6px" },
  ".cm-tooltip-autocomplete ul li[aria-selected]": { backgroundColor: "var(--accent)", color: "var(--accent-fg)" },
  ".cm-placeholder": { color: "var(--fg-faint)" },
  ".cm-matchingBracket": { backgroundColor: "var(--code-selection)", outline: "none" },
});

export const CodeEditor = forwardRef<
  CodeEditorHandle,
  {
    initialValue: string;
    schema?: SQLNamespace;
    defaultSchema?: string;
    onChange?: (value: string) => void;
    onRun?: () => void;
    placeholder?: string;
    ariaLabel?: string;
  }
>(function CodeEditor({ initialValue, schema, defaultSchema, onChange, onRun, placeholder, ariaLabel = "SQL editor" }, ref) {
  const host = useRef<HTMLDivElement>(null);
  const view = useRef<EditorView | null>(null);
  const langConf = useRef(new Compartment());
  const onRunRef = useRef(onRun);
  const onChangeRef = useRef(onChange);
  onRunRef.current = onRun;
  onChangeRef.current = onChange;

  useEffect(() => {
    if (!host.current) return;
    const runKeys = Prec.highest(
      keymap.of([
        {
          key: "Mod-Enter",
          preventDefault: true,
          run: () => {
            onRunRef.current?.();
            return true;
          },
        },
        { key: "Mod-/", run: toggleComment },
      ]),
    );
    const v = new EditorView({
      parent: host.current,
      state: EditorState.create({
        doc: initialValue,
        extensions: [
          runKeys,
          lineNumbers(),
          highlightActiveLineGutter(),
          history(),
          drawSelection(),
          indentOnInput(),
          bracketMatching(),
          closeBrackets(),
          autocompletion({ activateOnTyping: true }),
          highlightActiveLine(),
          syntaxHighlighting(highlight),
          keymap.of([...closeBracketsKeymap, ...defaultKeymap, ...historyKeymap, ...completionKeymap, indentWithTab]),
          langConf.current.of(sql({ dialect: PostgreSQL, upperCaseKeywords: true })),
          baseTheme,
          EditorView.lineWrapping,
          EditorView.contentAttributes.of({ "aria-label": ariaLabel, "data-testid": "sql-editor-input" }),
          placeholder ? cmPlaceholder(placeholder) : [],
          EditorView.updateListener.of((u) => {
            if (u.docChanged) onChangeRef.current?.(u.state.doc.toString());
          }),
        ],
      }),
    });
    view.current = v;
    return () => {
      v.destroy();
      view.current = null;
    };
    // The editor is created once; later prop changes are applied through compartments/handles.
  }, []);

  useEffect(() => {
    view.current?.dispatch({
      effects: langConf.current.reconfigure(sql({ dialect: PostgreSQL, upperCaseKeywords: true, schema, defaultSchema })),
    });
  }, [schema, defaultSchema]);

  useImperativeHandle(
    ref,
    () => ({
      getText: () => view.current?.state.doc.toString() ?? "",
      getRunnableText: () => {
        const v = view.current;
        if (!v) return "";
        const sel = v.state.selection.main;
        const text = sel.empty ? v.state.doc.toString() : v.state.sliceDoc(sel.from, sel.to);
        return text.trim() ? text : v.state.doc.toString();
      },
      setText: (text: string) => {
        const v = view.current;
        if (!v) return;
        v.dispatch({ changes: { from: 0, to: v.state.doc.length, insert: text }, selection: { anchor: text.length } });
        v.focus();
      },
      insert: (text: string) => {
        const v = view.current;
        if (!v) return;
        v.dispatch(v.state.replaceSelection(text));
        v.focus();
      },
      focus: () => view.current?.focus(),
    }),
    [],
  );

  return <div className="code-editor" ref={host} data-testid="sql-editor" />;
});
