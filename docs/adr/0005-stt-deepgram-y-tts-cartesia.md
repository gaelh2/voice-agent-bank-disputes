# ADR 0005: STT con Deepgram (`nova-3` / `flux-general-multi`) y TTS con Cartesia Sonic

- **Estado:** Aceptada
- **Fecha:** 2026-12-13

## Contexto

El Carril A requiere STT y TTS en streaming con baja latencia y buena calidad en **español de México**. Gael usará el crédito gratis de Deepgram ($200 USD) y el plan Pro de Cartesia ($5 USD/mes).

## Opciones consideradas

### STT
1. **Deepgram `nova-3` monolingüe (`es-419` en streaming)** ([Changelog](https://developers.deepgram.com/changelog/2026/8/4)) + VAD local (Silero). Tarifa: $0.0048/min promo ($0.0077 regular).
2. **Deepgram `flux-general-multi` (`language_hint=es`)** ([Flux Language Prompting](https://developers.deepgram.com/docs/flux/language-prompting)): modelo conversacional con detección nativa de fin de turno. Tarifa: $0.0078/min.

### TTS
1. **Cartesia Sonic 3.5 / 3.6** ([Sonic 3.5 docs](https://docs.cartesia.ai/build-with-cartesia/tts-models/sonic-3-5), [Cartesia ES](https://www.cartesia.ai/es/sonic)): voces nativas de español de México, TTFA ~213–267 ms p50, 100K créditos/mes (~133 min de audio TTS ≈ ~250 min de llamada) en Plan Pro ($5 USD/mes).
2. **ElevenLabs (`eleven_v3_conversational`)**: referencia de naturalidad en español como plan B si la prosodia mexicana de Cartesia no convence a oído.

## Decisión

Poner STT y TTS detrás de interfaces intercambiables en Pipecat. Arrancar F3 con **Deepgram (`nova-3` `es-419`)** y **Cartesia Sonic (voz de español de México)**, y en **F5** comparar `nova-3` (`es-419`) vs `flux-general-multi` (`language_hint=es`) con audio real en español de México. Mantener ElevenLabs como plan B para TTS si Gael evalúa que la naturalidad de Cartesia no es suficiente.

## Por qué

- Aprovecha el crédito gratis de $200 USD en Deepgram (sobra para cientos de horas) y el plan de $5 USD/mes de Cartesia.
- En voz conversacional, el *turn detection* (saber cuándo terminó de hablar el usuario sin cortarlo ni tardar 2 s) impacta tanto como la precisión de transcripción; comparar `nova-3` + VAD contra `flux-general-multi` enseña esa diferencia de primera mano.

## Qué se pierde

- El plan Pro de Cartesia (~133 min de audio TTS generado/mes) es el principal límite del presupuesto mensual; requiere tope de duración por llamada (5 min) y desactivar *overage* automático.
- Dependencia de dos proveedores de audio distintos (dos API keys).

## Qué nos haría cambiar de opinión

- Que la voz mexicana de Cartesia suene artificial en pruebas reales → probar ElevenLabs detrás de la misma interfaz.
- Que `flux-general-multi` muestre latencia o precisión superior en español de México en F5 → adoptarlo como STT por defecto.

## Desacuerdo entre Claude y Devin y resolución

- **Propuesta inicial de Claude:** Deepgram STT y Cartesia TTS como candidatos genéricos a confirmar con audio real.
- **Aporte de Devin:** precisar modelos concretos (`nova-3` `es-419` vs `flux-general-multi` con turn detection nativo; Cartesia Sonic 3.5/3.6 con voces mexicanas y ElevenLabs como plan B).
- **Resolución:** Claude aceptó la comparativa `nova-3` vs `flux-general-multi` y ElevenLabs como plan B.
