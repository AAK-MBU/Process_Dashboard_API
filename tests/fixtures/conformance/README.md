# RJSF-konformitetssuite for procesoverblikket

Hver fil i `cases/` er en case, som procesoverblikkets formularer skal behandle på samme måde som referencen. Referencen er RJSF 6.5 med `@rjsf/validator-ajv8`, sat op som i Spiff Arena: Spiffs `data-url`-format og `ajv-errors`. Extensions bruger Spiffs egne regler fra `CustomForm.tsx`, overført i `spiff-extensions.mjs`.

## Casefiler

| Nøgle | Indhold |
|---|---|
| `id`, `description` | Navn og hvad casen viser |
| `schema`, `uiSchema`, `formData` | Input som fra API'et, og formData som brugeren har udfyldt |
| `extensions: true`, `today` | Casen bruger Spiff-extensions. "I dag" er fast, så resultatet altid er det samme |
| `operation` | Kun i adfærdscases: `defaults` (formularen åbnes) eller `omitExtraData` (formularen sendes) |
| `expected` | Resultatet fra referencen. Genereres, skal ikke rettes i hånden |

`expected` i valideringscases:

- `valid`: om formData kan sendes.
- `errors`: de felter, der skal markeres med fejl, nøglet på feltsti (`vaerge.navn`, `rater.1.beloeb`, `(root)` for formularen som helhed). `keyword` og `message` er referencens og er kun vejledende. Fejltekster må gerne være danske og anderledes.
- `ignorable`: fejl, som referencen også melder, men som kun skyldes, at en betingelse har flere grene. De må vises, men skal ikke.

`expected` i adfærdscases er `formData` efter operationen.

## Sådan består en implementering en case

1. `valid` er den samme.
2. Præcis de feltstier, der står i `errors`, er markeret. Felter i `ignorable` må også være markeret.
3. Hvor `keyword` er `errorMessage`, vises `message` ordret.
4. I adfærdscases er `formData` den samme.

## Kommandoer

```bash
npm install
npm run generate   # skriver expected i alle cases ud fra referencen
npm run check      # fejler, hvis en case ikke længere svarer til referencen
```

Nye cases tilføjes som en fil i `cases/` uden `expected`, og derefter køres `npm run generate`.
