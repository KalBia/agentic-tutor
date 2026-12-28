import { ChevronRight } from "lucide-react";
import { memo, useEffect, useRef, useState, type ReactNode } from "react";
import Markdown, { type Components } from "react-markdown";
import rehypeKatex from "rehype-katex";
import remarkMath from "remark-math";
import { toMarkdown } from "../markdown";

/** A long formula scrolls sideways, and it shows that there is more of it. */
function Formula({ children }: { children: ReactNode }) {
  const box = useRef<HTMLSpanElement>(null);
  const [more, setMore] = useState(false);
  useEffect(() => {
    const element = box.current!;
    const measure = () => setMore(element.scrollWidth - element.clientWidth - element.scrollLeft > 4);
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    element.addEventListener("scroll", measure, { passive: true });
    // The fonts of formulas are loaded when the first one is shown, and change its width.
    document.fonts.addEventListener("loadingdone", measure);
    return () => {
      observer.disconnect();
      element.removeEventListener("scroll", measure);
      document.fonts.removeEventListener("loadingdone", measure);
    };
  }, []);
  return (
    <span className={`math ${more ? "more" : ""}`}>
      {/* oxlint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- scrolled with the keyboard */}
      <span className="slide" ref={box} tabIndex={0} role="group" aria-label="Wzór">
        <span className="katex-display">{children}</span>
      </span>
      {more && (
        <button
          type="button"
          aria-label="Przewiń wzór w prawo"
          onClick={() => box.current?.scrollBy({ left: 220, behavior: "smooth" })}
        >
          <ChevronRight size={16} />
        </button>
      )}
    </span>
  );
}

const components: Components = {
  span: ({ className, children, style, "aria-hidden": hidden }) =>
    className === "katex-display" ? (
      <Formula>{children}</Formula>
    ) : (
      <span className={className} style={style} aria-hidden={hidden}>
        {children}
      </span>
    ),
  a: ({ children, href }) => (
    <a href={href} target="_blank" rel="noreferrer">
      {children}
    </a>
  ),
  img: ({ alt }) => <>{alt}</>, // nothing is loaded from an address the model made up
  // Headings of the model must not compete with those of the page.
  h1: ({ children }) => <h3>{children}</h3>,
  h2: ({ children }) => <h3>{children}</h3>,
};

// Inside a button: no paragraphs, links or other buttons.
const flatComponents: Components = {
  p: ({ children }) => <>{children} </>,
  a: ({ children }) => <>{children}</>,
  img: ({ alt }) => <>{alt}</>,
};

/** Text of the model: Markdown and LaTeX. Raw HTML in it is shown as text. */
export const Rich = memo(({ text, flat = false }: { text: string; flat?: boolean }) => (
  <Markdown
    remarkPlugins={[remarkMath]}
    rehypePlugins={[[rehypeKatex, { throwOnError: false, strict: false }]]}
    components={flat ? flatComponents : components}
  >
    {toMarkdown(text)}
  </Markdown>
));
