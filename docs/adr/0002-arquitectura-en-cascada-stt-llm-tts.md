# ADR 0002: Arquitectura en cascada (STT → LLM → TTS) frente a voz-a-voz

- **Estado:** Aceptada
- **Fecha:** 2026-12-13

## Contexto

Para el agente de voz del Carril A existen dos arquitecturas principales: un modelo unificado *speech-to-speech* (voz-a-voz directo) o un pipeline en cascada `STT → LLM → TTS`.

## Opciones consideradas

1. **Modelo voz-a-voz (speech-to-speech):** menor latencia teórica y mejor manejo de tono/prosodia nativa, pero oculta el texto intermedio, dificulta auditar decisiones y amarra todo a un solo proveedor.
2. **Pipeline en cascada `STT → LLM → TTS` (elegida):** tres etapas desacopladas detrás de interfaces.

## Decisión

Usar una arquitectura en cascada **`STT → LLM → TTS`** con medición independiente de cada etapa y latencia total boca-a-oído.

## Por qué

Es un proyecto de aprendizaje donde ver cada pieza vale más que ahorrar cien milisegundos al principio. La cascada permite:
- Inspeccionar exactamente qué transcribió el STT en español de México.
- Auditar el prompt, los tool calls y la respuesta del LLM.
- Comparar modelos de LLM (D4) y proveedores de STT/TTS (D5) cambiando una sola pieza a la vez.

## Qué se pierde

- Mayor latencia base frente a modelos voz-a-voz nativos (suma de STT + TTFT del LLM + TTFA del TTS).
- Pérdida de matices acústicos del usuario (ej. sarcasmo o emoción en la voz) al pasar por texto.

## Qué nos haría cambiar de opinión

- Que el proyecto pase de aprendizaje a producción con requisito estricto de latencia <300 ms boca-a-oído y sin necesidad de auditar/intercambiar cada etapa por separado.

## Desacuerdo entre Claude y Devin y resolución

- Sin desacuerdo: ambos coincidimos desde la primera ronda en que la cascada es la opción correcta para el objetivo didáctico.
