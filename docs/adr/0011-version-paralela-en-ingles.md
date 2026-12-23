# ADR 0011: Versión paralela del agente bancario en inglés de EE. UU.

- **Estado:** Aceptada
- **Fecha:** 2026-12-23

## Contexto

La demo bancaria sirve como evidencia de portafolio. Gael necesita grabar videos en inglés para compartirlos en Upwork sin perder la versión original en español de México.

## Opciones consideradas

1. **Traducir directamente la versión existente:** más simple, pero destruye la demo en español.
2. **Copiar el paquete `bank/` completo:** permite iterar rápido, pero duplica reglas de negocio y candados de seguridad.
3. **Perfil de idioma dentro del mismo paquete (elegida):** comparte pipeline, herramientas y guardrails; cambia datos, textos, voz, moneda e interfaz.

## Decisión

- `BANK_LOCALE` admite `es-MX` y `en-US`. `es-MX` sigue siendo el valor por defecto y corre en el puerto 7861; `en-US` corre con `scripts/demo_bank_en.sh` en el puerto 7862.
- Los datos ficticios de cada idioma viven en `demo_data.json` y `demo_data.en.json`. La versión inglesa usa un escenario estadounidense ficticio: USD, `America/Chicago`, cliente Emily Carter, comercios en inglés, ventana de reclamo de 60 días y folios `DSP-`.
- El pipeline ajusta Deepgram a `en-US` y Cartesia a `en` según el perfil. Las voces pueden configurarse por separado con `CARTESIA_VOICE_ID_ES` y `CARTESIA_VOICE_ID_EN`; la voz Aura de respaldo en inglés es `aura-2-thalia-en`.
- Las instrucciones del modelo, las respuestas de herramientas, los esquemas de herramientas y la interfaz web se localizan sin duplicar la lógica de verificación, apertura de casos, transferencias ni métricas.
- Los montos internos pasan a llamarse `amount_cents` y el umbral `human_review_threshold_cents`; los nombres antiguos con `mxn` se conservan como alias de compatibilidad.
- Los plazos y umbrales de la versión inglesa son supuestos ficticios de demo, no una representación de reglas bancarias o legales estadounidenses.

## Qué se pierde

- Hay dos páginas HTML muy parecidas. Si la interfaz crece, conviene extraer los textos a un catálogo compartido.
- La personalización de voces depende de variables de entorno porque Cartesia identifica las voces por ID.

## Qué nos haría cambiar de opinión

- Que aparezca un tercer idioma o región: convendría mover todos los textos de herramientas e interfaz a un catálogo i18n explícito.
- Que la demo deje de ser solo portafolio y se use con reglas reales de un banco: los plazos, montos, verificación y divulgaciones tendrían que venir de configuración validada por ese banco.
