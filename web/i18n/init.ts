import i18n, { type Resource } from "i18next";
import { initReactI18next } from "react-i18next";

import enApp from "@/locales/en/app.json";
import enStudy from "@/locales/en/study.json";
import { normalizeLanguage, type AppLanguage } from "./languages";

export { APP_LANGUAGES, isAppLanguage, normalizeLanguage } from "./languages";
export type { AppLanguage } from "./languages";

let _initialized = false;

export function initI18n(language?: unknown) {
  if (_initialized) return i18n;

  const resources: Resource = {
    en: { app: { ...enApp, ...enStudy } },
  };

  i18n.use(initReactI18next).init({
    resources,
    lng: normalizeLanguage(language),
    fallbackLng: "en",
    // Use a single default namespace to keep lookups simple.
    // We intentionally keep keySeparator disabled so keys like "Generating..." remain valid.
    // nsSeparator too: keys like "Query:" or "http://localhost:8080" would otherwise split as ns:key.
    defaultNS: "app",
    ns: ["app"],
    keySeparator: false,
    nsSeparator: false,
    interpolation: {
      escapeValue: false,
    },
    returnEmptyString: false,
    returnNull: false,
  });

  _initialized = true;
  return i18n;
}

type Catalog = Record<string, string>;
type CatalogModule = Promise<{ default: Catalog }>;

// Study features have their own translation coverage. Load both files in
// parallel and keep the same per-key English fallback as the rest of the UI.
async function loadCatalog(app: CatalogModule, study?: CatalogModule): Promise<Catalog> {
  const [base, extra] = await Promise.all([app, study]);
  return { ...base.default, ...extra?.default };
}

const catalogs: Record<Exclude<AppLanguage, "en">, () => Promise<Catalog>> = {
  zh: () => loadCatalog(import("@/locales/zh/app.json"), import("@/locales/zh/study.json")),
  "zh-tw": () => loadCatalog(import("@/locales/zh-tw/app.json"), import("@/locales/zh-tw/study.json")),
  es: () => loadCatalog(import("@/locales/es/app.json")),
  fr: () => loadCatalog(import("@/locales/fr/app.json"), import("@/locales/fr/study.json")),
  de: () => loadCatalog(import("@/locales/de/app.json"), import("@/locales/de/study.json")),
  uk: () => loadCatalog(import("@/locales/uk/app.json"), import("@/locales/uk/study.json")),
  pl: () => loadCatalog(import("@/locales/pl/app.json"), import("@/locales/pl/study.json")),
  pt: () => loadCatalog(import("@/locales/pt/app.json"), import("@/locales/pt/study.json")),
  vi: () => loadCatalog(import("@/locales/vi/app.json"), import("@/locales/vi/study.json")),
  ja: () => loadCatalog(import("@/locales/ja/app.json"), import("@/locales/ja/study.json")),
  tr: () => loadCatalog(import("@/locales/tr/app.json"), import("@/locales/tr/study.json")),
  ko: () => loadCatalog(import("@/locales/ko/app.json"), import("@/locales/ko/study.json")),
  it: () => loadCatalog(import("@/locales/it/app.json"), import("@/locales/it/study.json")),
  hu: () => loadCatalog(import("@/locales/hu/app.json"), import("@/locales/hu/study.json")),
  ru: () => loadCatalog(import("@/locales/ru/app.json")),
};

export async function ensureLanguage(language: AppLanguage) {
  if (language === "en" || i18n.hasResourceBundle(language, "app")) return;
  i18n.addResourceBundle(language, "app", await catalogs[language](), true, true);
}
