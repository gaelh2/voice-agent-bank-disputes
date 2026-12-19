# ADR 0008: Privacidad, manejo de secretos y datos ficticios

- **Estado:** Aceptada
- **Fecha:** 2026-12-13

## Contexto

Incluso en un proyecto de aprendizaje, un agente de voz procesa audio, teléfonos, transcripciones y credenciales de APIs externas (Anthropic, Deepgram, Cartesia, y eventualmente Aircall y Odoo). Es importante practicar buenos hábitos de privacidad y seguridad desde el día uno.

## Opciones consideradas

1. **Guardar audio crudo y payloads completos para depuración rápida:** facilita reproducir bugs, pero expone PII y credenciales (`token` del webhook) en disco y base de datos.
2. **Minimización de datos, enmascaramiento en logs, redacción de secretos y datos 100% ficticios en pruebas (elegida).**

## Decisión

1. **Aviso explícito al inicio de cada llamada (Carril A):** el agente informa desde el primer turno que es un asistente de inteligencia artificial y si la interacción se registra/transcribe.
2. **Sin almacenamiento de audio por defecto:** no se guardan grabaciones `.wav`/`.mp3`/`.pcm` en disco ni en BD (y `.gitignore` excluye archivos de audio y carpetas `recordings/` y `audio/`).
3. **Enmascaramiento en logs:** los números telefónicos (`raw_digits` y teléfonos dictados) se enmascaran antes de escribirse en logs (ej. `+5255****0001`).
4. **Redacción de secretos en webhooks:** el campo `token` del payload de Aircall se valida con `hmac.compare_digest` y **se redacta antes de guardar `raw_payload` en Postgres**; nunca se loguea el payload crudo sin redactar.
5. **Secretos solo por variables de entorno:** ninguna credencial en el repositorio (solo `.env.example`).
6. **Datos estrictamente ficticios:** todas las pruebas, fixtures, citas y contactos usados en desarrollo y CI usan datos inventados.
7. **Desambiguación sin fuga de datos de otros clientes:** cuando `find_appointments_by_name` devuelve más de una reservación con el mismo nombre, el agente pregunta **servicio y fecha** para identificar la cita correcta y **nunca lee en voz alta** datos de reservaciones de otros clientes.

## Por qué

Evita filtraciones accidentales de llaves o datos personales y deja el proyecto alineado con buenas prácticas reales de telefonía e IA conversacional.

## Qué se pierde

- Sin guardar audio por defecto, depurar errores sutiles de STT requiere reproducir la prueba en vivo (o habilitar grabación temporal local de forma explícita y fuera de git).

## Qué nos haría cambiar de opinión

- Necesidad puntual en F5 de correr un benchmark reproducible sobre el mismo set de audios grabados por Gael con consentimiento explícito; en ese caso los audios vivirían fuera del repositorio (ignorados por `.gitignore`) y bajo una bandera explícita de evaluación.

## Desacuerdo entre Claude y Devin y resolución

- **Propuesta inicial de Claude:** aviso de IA/grabación, sin audio por defecto, teléfonos enmascarados y secretos solo en env.
- **Agregado de Devin:** redactar explícitamente el campo `token` del webhook de Aircall antes de guardar `raw_payload` en Postgres y nunca loguear el payload crudo.
- **Resolución:** Claude aceptó el agregado y reforzó la regla de datos estrictamente ficticios en pruebas y fixtures.
