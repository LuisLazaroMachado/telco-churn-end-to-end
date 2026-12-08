# Arquitectura y decisiones de diseño (versión en español)

8 de diciembre de 2026 · Luis Lazaro Machado

## Para qué sirve este documento

Este documento explica, en español y con palabras simples, cómo encajan las piezas del proyecto telco-churn-end-to-end y por qué se eligió cada tecnología. Es la traducción comentada de [architecture.md](architecture.md), la versión en inglés.

Cómo leerlo:

- Empieza por la **visión general**: los diagramas muestran el sistema completo de un vistazo.
- Las **decisiones** siguen el formato que usan las empresas: qué opciones había, cuál se eligió, por qué y qué se sacrificó.
- Si una palabra técnica no se entiende, búscala en el **glosario** al final.

## Visión general del sistema

El modelo vive en dos lugares: dentro de la app web, para personas, y como API en AWS Lambda, para cualquier programa. Cada `git push` a `main` prueba el código y actualiza la API sin intervención manual.

**Cómo se usa:**

```mermaid
flowchart LR
    visitante["Visitante (navegador)"] --> app["App web (Streamlit)"]
    app --> gemini["Google Gemini (mensajes)"]
    app --> url["Function URL (dirección pública)"]
    otros["Otros sistemas (CRM, app móvil)"] --> url
    url --> lambda["AWS Lambda (FastAPI en un contenedor)"]
```

**Cómo se publica:**

```mermaid
flowchart LR
    push["git push a main"] --> gha["GitHub Actions (tests)"]
    gha --> ecr["Amazon ECR (imágenes)"]
    ecr --> lambda["AWS Lambda (función actualizada)"]
```

**De dónde salen los datos:**

```mermaid
flowchart LR
    csv["CSV de IBM Telco (no está en el repo)"] --> tools["Excel, Python, PostgreSQL, Power BI"]
    csv --> export["export_app_data.py"]
    export --> json["app_data.json (coeficientes y totales)"]
    json --> app["App web"]
    json --> api["Imagen de la API"]
```

En el primer diagrama, una persona usa la app web, que calcula el riesgo por su cuenta o se lo pregunta a la API; otros sistemas llegan a la API por la misma dirección pública. En el segundo, GitHub Actions prueba cada cambio, guarda la imagen nueva en ECR y actualiza Lambda.

| Componente | Tecnología | Para qué sirve |
| --- | --- | --- |
| Análisis | Excel, Python, PostgreSQL, Power BI | El mismo análisis en cuatro herramientas, comparado cifra por cifra |
| Modelo | Regresión logística con 5 datos | Calcula la probabilidad de irse; sus coeficientes están en `app/app_data.json` |
| App web | Streamlit en Streamlit Community Cloud | Simulador de riesgo, evaluación de listas de clientes, comparación de motores y gráficos para personas |
| API REST | FastAPI + Uvicorn | El mismo modelo para otros programas (`/predict`, `/predict/batch`) |
| Empaquetado | Imagen de Docker (`python:3.12-slim`) | Una sola "caja" que funciona igual en tu PC, en GitHub y en AWS |
| Alojamiento | AWS Lambda + Function URL | Enciende el contenedor solo cuando llega una petición |
| Almacén de imágenes | Amazon ECR | Guarda las imágenes de la API; conserva las 3 últimas |
| CI/CD | GitHub Actions | Prueba cada push y publica `main` en AWS |
| Mensajes de retención | Google Gemini (API compatible con OpenAI) | Escribe un mensaje corto para cada cliente |

## Qué pasa en una petición a la API

Cuando un programa pide el riesgo de un cliente, la petición recorre estos pasos:

1. El programa envía `POST /predict` con los cinco datos del cliente en formato JSON (texto con forma de diccionario).
2. La **Function URL** de Lambda (la dirección pública) recibe la petición por HTTPS, la versión segura de HTTP.
3. Si no hay ningún contenedor encendido, Lambda enciende uno a partir de la imagen. Esto es el **arranque en frío**. El *Lambda Web Adapter* arranca Uvicorn y espera a que `GET /health` responda antes de dejar pasar peticiones.
4. FastAPI **valida los datos** con las reglas escritas en `api/main.py`. Si llega un valor imposible, como una antigüedad negativa o un contrato que no existe, responde con un error 422 y el cálculo ni siquiera se ejecuta.
5. `app/risk.py` suma el efecto de cada dato al punto de partida (el intercepto) y convierte el total en una probabilidad.
6. La API devuelve la probabilidad, el nivel de riesgo y el efecto de cada dato.
7. Si siguen llegando peticiones, el mismo contenedor las responde sin volver a arrancar (**petición en caliente**). Tras un rato sin tráfico, Lambda lo apaga.

La app web y la API usan el mismo archivo `app/risk.py`, así que siempre dan el mismo resultado.

## Mediciones reales

La API en AWS da exactamente el mismo resultado que el cálculo local, pero tarda unos 180 ms en caliente y 4.2 segundos en frío. Se midió el 8 de diciembre de 2026 desde el servidor de Streamlit Community Cloud, con el botón "Run comparison" de la app: 17 peticiones por motor para el mismo cliente (3 meses, mes a mes, fibra óptica, cheque electrónico, 107.95 al mes).

| Motor | Primera llamada | Mediana | Más rápida | Probabilidad | Fallas |
| --- | --- | --- | --- | --- | --- |
| Local (dentro de la app) | 0.018 ms | 0.006 ms | 0.006 ms | 0.8032 | 0 |
| API en AWS (Lambda) | 4,190 ms | 182.8 ms | 179.5 ms | 0.8032 | 0 |

Qué muestran los números:

- **La precisión es idéntica:** los dos motores usan los mismos coeficientes.
- **La primera llamada a la API tardó unos 4.2 segundos,** porque Lambda tuvo que encender el contenedor. Las siguientes tardaron unos 180 ms.
- **Una llamada en caliente es unas 30,000 veces más lenta que el cálculo local,** pero sigue por debajo de un quinto de segundo, algo que una persona siente como instantáneo. Casi todo ese tiempo es el viaje por internet entre el servidor de la app y AWS (región us-east-2, Ohio). El cálculo en sí tarda microsegundos.
- **Es una sola medición, no un estudio:** los tiempos cambian según la red y según si Lambda estaba apagado.

## Las 9 decisiones de diseño

Cada decisión dice qué opciones había, cuál se eligió, por qué y qué se sacrificó. Así se documentan las decisiones de arquitectura en las empresas.

### D1. Usar la regresión logística y no el Random Forest

- **Opciones:** regresión logística (AUC 0.818) o Random Forest (AUC 0.830 con 5 datos, 0.838 con 45 columnas).
- **Elección:** regresión logística.
- **Por qué:** se puede mostrar y explicar el efecto de cada dato, que es justo lo que hace el "recibo" de la app. Además es el mismo modelo construido en Excel, así que todas las herramientas se pueden comparar contra él.
- **Qué se sacrifica:** unos 0.02 de AUC, medidos en una sola división entre entrenamiento y prueba.

### D2. Ofrecer el modelo dentro de la app y también como API

- **Opciones:** solo dentro de la app, solo como API, o ambos.
- **Elección:** ambos. La API es la fuente de verdad para los demás sistemas, y el cálculo local queda como respaldo.

| Situación | Local (dentro de la app) | API (Lambda) |
| --- | --- | --- |
| Una persona usa el simulador | Más rápido: no viaja por internet | Más lento: unos 180 ms por respuesta |
| Otro sistema (CRM, app móvil) necesita el riesgo | No es posible | Cualquier programa puede llamarla |
| Se reentrena el modelo | Hay que actualizar cada copia | Se actualiza una vez y todos lo reciben |
| Muchas peticiones a la vez | Limitado a un servidor pequeño | Lambda enciende más copias |
| Internet o AWS fallan | Sigue funcionando | Falla, y la app usa el cálculo local |
| Costo | Gratis | Gratis hasta 1 millón de peticiones al mes |
| Primera petición tras un rato sin uso | Instantánea | Arranque en frío (unos 4 s medidos) |

### D3. Publicar la API en AWS Lambda

| Opción | Cómo funciona | Costo con poco tráfico | Principal desventaja |
| --- | --- | --- | --- |
| **AWS Lambda** (elegida) | Enciende el contenedor por petición y lo apaga sin uso | Nivel gratuito: 1 millón de peticiones y 400,000 GB-segundos al mes | Arranques en frío (unos 4 s medidos) |
| AWS App Runner | Servicio administrado de contenedores | Se paga mientras está encendido | Cerrado a clientes nuevos desde el 30 de abril de 2026 |
| Amazon ECS (Fargate, Express Mode) | Contenedores que siguen encendidos | Se paga por las tareas encendidas, aunque no haya tráfico | Más piezas que configurar (clúster, red) |
| Un servidor virtual (Amazon EC2) | Un servidor encendido todo el tiempo | Se paga cada hora que está encendido | Actualizaciones, seguridad y escalado manuales |
| Render (plan gratuito) | Contenedor desde el Dockerfile, sin tarjeta | Gratis | Se duerme tras 15 minutos sin uso; tarda cerca de un minuto en despertar |

- **Por qué Lambda:** una API con tráfico ocasional encaja con el pago por petición, se mantiene dentro del nivel gratuito y no necesita mantener servidores. Además, coincide con las habilidades de AWS que piden los puestos de datos y nube.
- **Cuándo cambiaría:** con tráfico alto y constante todo el día, un servicio con contenedores siempre encendidos (como ECS) puede salir más barato por petición y evita los arranques en frío.

### D4. Empaquetar la API como imagen de Docker

- **Opciones:** un paquete `.zip` de Lambda con el código de Python, o una imagen de contenedor.
- **Elección:** imagen de contenedor.
- **Por qué:** la misma imagen funciona en una laptop con `docker run`, en la prueba de humo de GitHub y en Lambda. El *Lambda Web Adapter* solo se activa dentro de Lambda, así que el código de la API no cambió.
- **Detalles:** el `.dockerignore` funciona como lista blanca y deja fuera `.env` y los datos; el contenedor no corre como administrador; solo se instalan FastAPI y Uvicorn, así que la imagen es liviana.

### D5. Guardar las imágenes en Amazon ECR con regla de limpieza

- **Elección:** un repositorio privado de ECR que conserva solo las 3 últimas imágenes.
- **Por qué:** Lambda descarga las imágenes de ECR en la misma cuenta y región. Guardar 3 permite volver a la versión anterior si una falla, con un almacenamiento mínimo.
- **Descartado:** una regla por antigüedad, porque podría borrar la imagen que usa la función si el código pasa un tiempo sin cambios.

### D6. Que GitHub publique con OIDC y no con llaves guardadas

- **Opciones:** guardar una llave de acceso de AWS como secreto en GitHub, o usar OpenID Connect (OIDC).
- **Elección:** OIDC con un rol de IAM.
- **Por qué:** GitHub recibe permisos temporales en cada ejecución, y no existe ninguna llave permanente que se pueda filtrar. El rol solo confía en la rama `main` de este repositorio, y solo puede subir imágenes a este repositorio de ECR y actualizar esta única función (mínimo privilegio).
- **Lección aprendida:** los repositorios de GitHub creados después del 15 de julio de 2026 se identifican con los números de ID del dueño y del repositorio (`repo:dueño@id/repo@id:ref:refs/heads/main`). La regla de confianza del rol tuvo que usar ese formato para que AWS aceptara la petición.

### D7. Publicar solo si pasan los tests

- **Elección:** un flujo con tres trabajos: `pytest` (tests de Python, de la API y de SQL contra un PostgreSQL 17 temporal), `docker` (construye la imagen y comprueba que `/predict` devuelve 0.8032) y `deploy`, que solo corre en `main` y solo si los otros dos pasan.
- **Lección aprendida:** Lambda solo acepta imágenes de una sola arquitectura y sin metadatos de procedencia (*provenance* y *SBOM*), así que `deploy` construye con `--platform linux/amd64 --provenance=false --sbom=false`.

### D8. Controlar los costos

- AWS Budgets: una alerta ante cualquier gasto y un presupuesto de 1 USD al mes con alerta al 50%.
- Lambda solo corre cuando llega una petición, y el nivel gratuito cubre mucho más tráfico del que recibe un proyecto de portafolio.
- ECR conserva solo las 3 últimas imágenes.
- Interruptor de apagado: poner la concurrencia reservada de la función en 0 la detiene al instante.
- La app limita los mensajes del LLM a 3 por visita y, si fallan, muestra un ejemplo real guardado.

### D9. Publicar solo resúmenes, nunca filas de clientes

- La app web y la API usan solo `app/app_data.json`: los coeficientes del modelo y cifras totales. El CSV no está en el repositorio.
- El LLM recibe siete datos del perfil y ningún ID de cliente.

## Límites actuales y qué cambiaría en una empresa real

El proyecto funciona de punta a punta, pero le faltan piezas que una empresa exigiría en producción:

| Hoy | En un sistema de producción |
| --- | --- |
| Function URL pública, sin contraseña | API Gateway con claves de acceso u OAuth, y límites de peticiones por cliente |
| Arranques en frío de unos segundos | *Provisioned concurrency* para mantener contenedores encendidos, con costo extra |
| Coeficientes copiados en un archivo JSON | Un registro de modelos con versiones y reentrenamiento automático |
| Solo alertas de presupuesto | Monitoreo y alarmas de errores y tiempos de respuesta (Amazon CloudWatch) |
| Una sola división entre entrenamiento y prueba | Validación cruzada y seguimiento de la precisión del modelo en el tiempo |
| Entrenado con la muestra de IBM Telco | Reentrenado con los datos de clientes de la propia empresa |

## Glosario

| Término | Qué significa | Ejemplo en este proyecto |
| --- | --- | --- |
| API | Una "puerta" para que un programa le pida algo a otro | `POST /predict` devuelve el riesgo de un cliente |
| API REST | Una API que usa direcciones web y verbos como GET (consultar) y POST (enviar datos) | `GET /health`, `POST /predict` |
| FastAPI | Framework de Python para construir APIs; valida los datos con reglas que tú escribes | Las reglas de `Customer` en `api/main.py` |
| Uvicorn | Servidor que mantiene la API escuchando peticiones | `uvicorn api.main:app` |
| Imagen (Docker) | Paquete con las carpetas de una mini computadora ya preparada, más la orden de arranque | Linux + Python 3.12 + FastAPI + tu código |
| Contenedor | Una imagen encendida y funcionando | La API respondiendo dentro de Lambda |
| Dockerfile | La receta que dice cómo construir la imagen | `FROM python:3.12-slim`, `COPY`, `CMD` |
| ECR | El almacén de imágenes de AWS | Repositorio `telco-churn-api` |
| Lambda | Servicio de AWS que ejecuta tu código solo cuando llega una petición | Función `telco-churn-api` |
| Arranque en frío | La primera petición tras un rato sin uso, que espera a que se encienda el contenedor | 4,190 ms medidos |
| Function URL | La dirección pública de una función Lambda | `...lambda-url.us-east-2.on.aws` |
| CI/CD | Integración y despliegue continuos: probar y publicar automáticamente en cada cambio | El flujo de GitHub Actions |
| Prueba de humo | Una revisión rápida de que lo esencial enciende y responde | El trabajo `docker` comprueba que `/predict` da 0.8032 |
| OIDC | Estándar para que un servicio confíe en otro sobre quién eres, como "Iniciar sesión con Google" | AWS confía en GitHub cuando la petición viene de tu repo |
| Rol de IAM | Un conjunto de permisos que alguien se "pone" temporalmente | `github-actions-telco-deploy` |
| Mínimo privilegio | Dar solo los permisos estrictamente necesarios | El rol solo sube imágenes y actualiza una función |
| CRM | El programa donde una empresa guarda todo sobre sus clientes | El call center vería el riesgo en la ficha del cliente |
| Latencia | El tiempo que tarda una respuesta en llegar | 0.006 ms local frente a 183 ms por la API |
| Escalar | Atender más peticiones agregando más copias o más capacidad | Lambda enciende más contenedores con mucho tráfico |

## Referencias

- [Cambio de disponibilidad de AWS App Runner](https://docs.aws.amazon.com/ja_jp/apprunner/latest/dg/apprunner-availability-change.html)
- [Precios de AWS Lambda](https://www.aws.amazon.com/lambda/pricing/)
- [AWS Lambda Web Adapter](https://aws.github.io/aws-lambda-web-adapter)
- [Errores de imágenes de contenedor en Lambda (formatos de manifiesto)](https://www.repost.aws/knowledge-center/lambda-ecr-image-errors)
- [GitHub: identificadores inmutables en los tokens OIDC](https://github.blog/changelog/2026-04-23-immutable-subject-claims-for-github-actions-oidc-tokens)
- [Referencia de OIDC de GitHub](https://docs.github.com/en/actions/reference/security/oidc)
- [Límites del plan gratuito de Render](https://render.com/docs/free)
