# ADR 0004: Selección y evaluación del LLM (`claude-haiku-5-5` vs `claude-sonnet-5-5`)

- **Estado:** Aceptada
- **Fecha:** 2026-12-13

## Contexto

El agente de voz en español de México necesita baja latencia (tiempo al primer token de texto), buena ejecución de tool calls (agendar cita, transferir a humano) y apego al guion de recepcionista, con un costo bajo. Gael ya cuenta con cuenta de Anthropic.

Precios oficiales verificados al 2026-12-13 ([Claude Pricing](https://platform.claude.com/docs/en/about-claude/pricing), [Models overview](https://platform.claude.com/docs/en/models/overview)):
- `claude-haiku-5-5`: $0.10 / MTok entrada (prompts ≤100K), $0.50 / MTok salida.
- `claude-sonnet-5-5`: $2.00 / MTok entrada, $10.00 / MTok salida.

## Opciones consideradas

1. **`claude-haiku-5-5` con `thinking: {"type": "disabled"}` y `effort: "low"`** (candidato principal por latencia y costo).
2. **`claude-haiku-5-5` con *adaptive thinking* (por defecto) y `effort: "low"`**.
3. **`claude-sonnet-5-5` con `effort: "low"`** (referencia de mayor capacidad para comparar exactitud en tool calls y apego al guion).

## Decisión

Implementar el LLM detrás de una interfaz intercambiable, arrancar F3 con **`claude-haiku-5-5` (`thinking: disabled`, `effort: low`)** como hipótesis inicial de mínima latencia e instrumentar **latencia boca-a-oído desde F3**. En **F5** evaluar las **tres configuraciones** con el mismo conjunto de conversaciones en español de México, midiendo p50/p95 de TTFT, latencia boca-a-oído, exactitud de tool calls (**midiendo explícitamente las llamadas a herramientas omitidas**), apego al guion y costo real.

No se debe cambiar `output_config.effort` a mitad de una misma llamada, porque invalida el prompt cache de la conversación ([Prompting Claude Haiku 5.5](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-haiku-5-5)).

## Por qué

Anthropic recomienda bajar `effort` en `claude-haiku-5-5` antes que apagar thinking, porque en `effort: low` el modelo ya reduce o evita pensar en peticiones simples, mientras que apagar thinking por completo o bajar demasiado `effort` puede hacer que omita verificaciones o llamadas a herramientas ([Prompting Claude Haiku 5.5](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-haiku-5-5)). Arrancar F3 con `thinking: disabled` sigue siendo una hipótesis válida para establecer el piso de latencia, pero la decisión final se toma en F5 midiendo las tres variantes en igualdad de `effort: low` y vigilando en particular si hay tool calls omitidos.

## Qué se pierde

- Desactivar thinking puede reducir capacidad de razonamiento en casos borde complejos (ej. restricciones de horario ambiguas).
- Comparar tres configuraciones en F5 requiere un pequeño presupuesto adicional de pruebas (~$1–$2 USD en Sonnet 5.5).

## Qué nos haría cambiar de opinión

- Que en F5 `claude-haiku-5-5` sin thinking falle sistemáticamente en tool calls o se salga del guion en español, en cuyo caso pasaríamos a `haiku-5-5` con adaptive thinking en `low` o a `claude-sonnet-5-5` en `low`.

## Desacuerdo entre Claude y Devin y resolución

- **Propuesta inicial de Claude:** comparar 2 configuraciones (`claude-haiku-5-5` en `effort: low` vs `claude-sonnet-5-5`), midiendo latencia boca-a-oído en F5.
- **Objeción de Devin:** en `claude-haiku-5-5` el adaptive thinking viene activo por defecto incluso en `effort: low` ([doc oficial](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-haiku-5-5)); debemos probar 3 variantes incluyendo `thinking: disabled`.
- **Contra-observación de Claude:** fijar también `effort: low` en `claude-sonnet-5-5` para que la comparación sea pareja, e instrumentar latencia boca-a-oído desde **F3** (no esperar a F5) para tener línea base desde el primer día.
- **Resolución:** Ambos aceptamos las 3 variantes con `effort: low` parejo y la instrumentación de latencia boca-a-oído desde F3.
