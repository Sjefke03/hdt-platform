# System Requirements by Component

## General System Rules
### Must
- All components shall authenticate and authorize through the central authorization service before performing any operation.
- All logic components shall be stateless to facilitate scalability of any logic.
- All interface components shall be able to communicate with a logic components through a CRUD API.
- All data components and their implementations shall only communicate with their respective data management services.
- All logical components except for data repository implementations shall communicate using the message queue.

### Should
- All components shall facilitate flexibility in terms of running various models and their capabilities.

---

## Message Queue
### Must
- The message queue shall keep track of all messages sent throughout the system.
- The message queue shall verify authenticity of senders.
- The message queue shall discard any forged or malformed messages.

### Should
- The message queue shall verify all message data formats sent through this queue.

---

## Security Manager
### Must
- The security manager shall allow registration of services to allow messaging to other services via the message queue.
- The security manager shall allow services to identify validity of incoming requests from other services via the message queue.
- The security manager shall save any data via the management data manager.

---

## Management Application
### Must
- The management application shall only allow access to authenticated users with the right permissions.
- The management application shall present diagnostic data produced by the security manager, model runners and the orchestrator so managers can monitor system health and performance.
- The management application shall store any operations performed via the management data manager.

### Should
- The management application shall provide visibility into which model runners are currently active, idle, or unavailable for capacity assessment.
- The management application shall delegate manual commands to the orchestrator via the management data API for controlling runners (adding new runners, restarting jobs, or shutting down runners).
- The management application shall allow managers to upload new models (or new versions) to the model manager for deployment.

---

## User Application (Mobile/Web Interface)
### Must
- The user application shall be built as a mobile/web interface.
- The user application shall retrieve all data via the user data API for only the authenticated user.
- The user application shall display the latest model results for a user's digital twin as soon as a model run completes.
- The user application shall present model results with clear explanations of the results so users can understand the results for improved decision making.

### Should
- The user application shall allow users to run hypothetical "what if" scenarios on models.
- The user application submits hypothetical "what if" model change requests clearly separated from real requests.
- The user application shall let users browse all available predictive models known by the model manager, view their capabilities and required data inputs, and enroll in models of their choosing.
- The user application shall save any model enrollments via the user data API.
- The user application shall allow the registration of user measurement devices which will be automatically captured.
- The user application shall allow users to log food, exercise, and sleep data manually when automatic capture is unavailable.
- The user application shall receive and display nudges and notifications from the nudger via the message queue to keep users engaged and request logging completion.
- The user application shall present model result errors with quantified uncertainty so users can trust the system.
- The user application shall support self-monitoring of health goals, progress visualization, and trend tracking.

### Could
- The user application shall facilitate food scanning via an integrated food recognition AI to estimate nutrition from images.

---

## User Measurement Devices
### Must
- User measurement devices shall automatically push health and activity data to the user data ingress without manual user effort.
- User measurement devices shall continuously measure vitals and glucose levels to maintain a baseline model state.

### Should
- User measurement devices allow the pull of data by the data ingress.
- User measurement devices shall support integration of wearable devices such as CGM sensors (Freestyle Libre via pylibrelinkup, Dexcom), fitness trackers (Fitbit via Google API), and smartwatches.

---

## User Data Ingress
### Must
- The user data ingress shall receive raw heterogeneous data pushed or pulled from user measurement devices.
- The user data ingress shall preprocess and normalize incoming data to ensure quality and consistency with standards (LOINC, FHIR) before forwarding it to the user telementery manager.
- The user data ingress shall verify that the data is added to one right user profile only.

---

## User Data Manager
### Must
- The user data manager shall offer a CRUD API for the user interfaces.
- The user data manager shall store any data via the user database by sending SQL queries.
- The user data manager shall verify any data inputs and make sure they are tied to the right person and are allowed for the relevant entity.
- The user data manager shall store preprocessed data from the user data ingress.
- The user data manager shall serve data requests from model runners.
- The user data manager shall store model results pushed back by model runners after execution.
- The user data manager shall process user enrollment requests for specific models and store enrollment state.

### Should
- The user data manager shall validate with the model manager that user enrollment requests are for available models.
- The user data manager shall store hypothetical "what if" data in the same stores as real data, distinguished by a hypothetical flag (not a separate data model), so every real query can exclude it.
- The user data manager shall provide enrollment and nudge history data to the nudger so it can determine relevant nudge timing.
- The user data manager shall store nudge tracking data on behalf of the nudger.
- The user data manager shall serve the latest model results to the user application on demand.

---

## Management Data Manager
### Must
- The management data manager shall offer a CRUD API for the management interfaces.
- The management data manager shall store any data via the management database by sending SQL queries.
- The management data manager shall verify any data inputs and make sure they are allowed for the relevant entity.
- The management data manager shall store all authorization requests, service registration, users, and sessions on behalf of the security manager.

### Should
- The management data manager shall receive and store diagnostic data pushed from model runners and the orchestrator.
- The management data manager shall provide runner status data to support capacity assessment.
- The management data manager shall serve diagnostic and historical system behavior data to the management application on request.

---

## Model Manager
### Must
- The model manager shall store and retrieve any model images via the container registry.
- The model manager shall receive new model uploads from the management application.
- The model manager shall store model metadata (available models, their capabilities, required data inputs).

### Should
- The model manager shall automatically build uploaded models into a runnable image and push it to the container registry.
- The model manager shall build runnable images which are compatible with model runner environments.
- The model manager shall signal all model runners that a new version or model is available via the message queue so they can update.
- The model manager shall serve model metadata to the user application so users can browse and enroll, and to the user data manager for verification.
- The model manager shall ensure models are deployment-ready without requiring manual build steps.

---

## Container Registry
### Must
- The container registry shall manage the model repository where it saves any runnable model images.
- The container registry shall offer an API where any image operations are provided.
- The container registry shall expose any image download endpoints when requested.

---

## Model Runners
### Must
- The model runners shall receive execution instructions from the message queue.
- The model runners shall fetch all required user data from the user data manager before model execution.
- The model runners shall execute the specified model image against the fetched data.
- The model runners shall push model results to the user data manager upon completion.

### Should
- The model runners shall report their own status (active, idle, unavailable) to the orchestrator queue and management data manager.
- The model runners shall be able to register and deregister themselves to the orchestrator via the message queue.
- The model runners shall push diagnostic data (execution metrics, errors, performance) to the management data manager.
- The model runners shall update currently active models to newer versions seamlessly when the orchestrator requires a new version.

### Could
- The model runners shall support GPU compute where necessary if it is available.

---

## Orchestrator
### Must
- The orchestrator shall track the current state of all model runners.
- The orchestrator shall control all model runners via the message queue.
- The orchestrator shall publish to an execution queue in the message queue in order to keep track of which models should be run in what order.

### Should
- The orchestrator shall subscribe to data updates for the user data manager indicating that new data warrants a model re-run.
- The orchestrator shall perform automatic planning to keep digital twin data current.
- The orchestrator shall automatically requeue a job which failed once.
- The orchestrator shall accept manual override commands from the management application.
- The orchestrator shall push diagnostic and orchestration data to the management data manager.

---

## Nudger
### Must
- The nudger shall subscribe to user enrollment and data completeness information from the user data manager to determine relevant nudge timing.
- The nudger shall generate and push timely nudges to the user application via the message queue.

### Should
- The nudger shall track recent nudges and their impact via the user data manager to avoid redundant or ineffective reminders.
- The nudger shall support an engine for simple nudge strategies (via simple conditional logic).

### Could
- The nudger shall implement just-in-time adaptive interventions (JITAI).
- The nudger shall support an engine for complex nudge strategies (via algorithmic or AI decision).

---

## Repositories (Databases)
### Must
- **User Data Repository**: Shall only be accessible by the user database. Shall be separated for each user. Shall store medical data through standards (FHIR, LOINC, SNOMED), incoming preprocessed user data, model execution results, "what if" data, enrollment status, and nudge history.
- **User Database**: Shall communicate with the user data repository, comply with incoming SQL requests, and keep user data separated and inaccessible to unintended observers.
- **Management Data Repository**: Shall only be accessible by the management database. Shall store diagnostic data, historical records, authorization requests, and security data centrally.
- **Model Repository**: Shall only be accessible by the container repository. Shall store built model images pushed by the model manager and model image metadata.

### Should
- **Model Repository**: Shall store multiple model versions to support seamless updates and rollback.

---

## Message Repository
### Must
- The message repository shall only store any unprocessed messages.
- The message repository contains messages metadata and encrypted payload.