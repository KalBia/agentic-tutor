import { Dialog } from "@base-ui/react/dialog";
import { Menu, Moon, Plus, Search, Sun } from "lucide-react";
import { useState } from "react";
import { useApp } from "../app";
import { isDark, toggleTheme, usePrefs } from "../prefs";
import { HOME, parse, subjectHash, useHash } from "../route";
import { Logo, Orb } from "./Bits";

const RECENT = 7;

export function Side({ onLeave }: { onLeave?: () => void }) {
  const { library, search, goHome, goSubject } = useApp();
  const { pins, archive } = usePrefs();
  const route = parse(useHash());
  const live = library.subjects.map((s) => s.subject).filter((name) => !archive.includes(name));
  const pinned = pins.filter((name) => live.includes(name));
  const recent = live.filter((name) => !pinned.includes(name)).slice(0, RECENT);

  const list = (title: string, names: string[]) =>
    names.length > 0 && (
      <div>
        <h2>{title}</h2>
        <ul>
          {names.map((name) => (
            <li key={name}>
              <a
                className="row"
                href={subjectHash(name)}
                aria-current={route.page === "subject" && route.subject === name ? "page" : undefined}
                onClick={(event) => {
                  if (event.ctrlKey || event.metaKey) return;
                  event.preventDefault();
                  onLeave?.();
                  goSubject(name);
                }}
              >
                <Orb name={name} />
                <span className="cutoff">{name}</span>
              </a>
            </li>
          ))}
        </ul>
      </div>
    );

  return (
    <aside className="side" aria-label="Przedmioty">
      <Brand onLeave={onLeave} />
      <button
        type="button"
        className="find"
        onClick={() => {
          onLeave?.();
          search();
        }}
      >
        <Search size={18} aria-hidden="true" />
        Szukaj
        <kbd>Ctrl K</kbd>
      </button>
      <nav className="nav" aria-label="Twoje przedmioty">
        {list("Przypięte", pinned)}
        {list("Ostatnie", recent)}
      </nav>
      <div className="foot">
        {live.length > 0 ? (
          <button
            type="button"
            className="btn quiet"
            onClick={() => {
              onLeave?.();
              goHome({ subject: "" });
              // The list of subjects is where a new one is added.
              requestAnimationFrame(() => document.getElementById("pick")?.click());
            }}
          >
            <Plus size={18} aria-hidden="true" />
            Nowy przedmiot
          </button>
        ) : (
          <span />
        )}
        <ThemeButton />
      </div>
    </aside>
  );
}

function ThemeButton() {
  usePrefs();
  const dark = isDark();
  return (
    <button
      type="button"
      className="icon"
      onClick={toggleTheme}
      aria-label={dark ? "Włącz jasny motyw" : "Włącz ciemny motyw"}
      title={dark ? "Jasny motyw" : "Ciemny motyw"}
    >
      {dark ? <Sun size={18} /> : <Moon size={18} />}
    </button>
  );
}

const Brand = ({ onLeave }: { onLeave?: () => void }) => {
  const { goHome } = useApp();
  return (
    <a
      className="brand"
      href={HOME}
      onClick={(event) => {
        if (event.ctrlKey || event.metaKey) return;
        event.preventDefault();
        onLeave?.();
        goHome();
      }}
    >
      <Logo />
      AASD Tutor
    </a>
  );
};

/** The bar of a phone; the panel slides in from the side. */
export function MobileBar() {
  const { search } = useApp();
  const [open, setOpen] = useState(false);
  return (
    <header className="only-m mtop">
      <Brand />
      <button type="button" className="icon" onClick={search} aria-label="Szukaj">
        <Search size={20} />
      </button>
      <Dialog.Root open={open} onOpenChange={setOpen}>
        <Dialog.Trigger className="icon" aria-label="Przedmioty">
          <Menu size={20} />
        </Dialog.Trigger>
        <Dialog.Portal>
          <Dialog.Backdrop className="backdrop" />
          <Dialog.Popup className="drawer" aria-label="Przedmioty">
            <Side onLeave={() => setOpen(false)} />
          </Dialog.Popup>
        </Dialog.Portal>
      </Dialog.Root>
    </header>
  );
}
