# AI Requirements

All requirements follow SMART criteria and are non-implementation-specific (no mention of frameworks, protocols, or libraries).

| ID | Description | Status | Acceptance Criteria | Updated |
|----|-------------|--------|---------------------|---------|

## REQ-001 — User Profile Management

**Status:** Implemented
**Updated:** 2026-04-21

The system shall allow a user to create, retrieve, and update a personal health profile containing at minimum display name, date of birth, and biological sex.

**Acceptance criteria:**
- Creating a profile for a new user succeeds and returns the stored profile.
- Creating a profile for an existing user does not overwrite existing data.
- Updating a profile applies only the supplied fields; omitted fields remain unchanged.
- Retrieving a profile for a user with no profile returns a "not found" indicator.

---

## REQ-002 — Model Unenrollment

**Status:** Implemented
**Updated:** 2026-04-21

The system shall allow a user to remove their enrollment from a predictive model. After removal, the model shall no longer trigger auto-simulations for that user.

**Acceptance criteria:**
- Unenrolling a currently enrolled model returns a success response.
- Subsequent auto-trigger events for that model are not fired for the unenrolled user.
- Unenrolling a model the user is not enrolled in returns zero deletions without error.

---

## REQ-003 — Food Log Submission

**Status:** Implemented
**Updated:** 2026-04-21

The system shall allow a user to log individual meal events including food name, carbohydrate amount in grams, meal type, and meal time. Submitted food logs shall be retrievable as a chronological list.

**Acceptance criteria:**
- A submitted food log entry is persisted and appears in the retrieval list.
- The retrieval list is ordered by most recent first.
- Submitting a food log with a carbohydrate value triggers auto-simulation for any enrolled model that declares food intake as a trigger input.

---

## REQ-004 — Nudge History Retrieval

**Status:** Implemented
**Updated:** 2026-04-21

The system shall allow a user to retrieve a history of health notifications (nudges) previously generated for them.

**Acceptance criteria:**
- The returned list is ordered by most recent first.
- Each entry includes at minimum the time sent, action identifier, and notification message.
- Requesting nudge history for a user with no notifications returns an empty list without error.

---

## REQ-005 — Per-Run Detail Retrieval

**Status:** Implemented
**Updated:** 2026-04-21

The system shall allow a user to retrieve the full detail of a single model run by its run identifier, including inputs provided and outputs produced.

**Acceptance criteria:**
- Requesting a valid run ID owned by the user returns the run detail.
- Requesting a run ID that does not exist or belongs to a different user returns a "not found" indicator.

---

## REQ-006 — Telemetry Data Deletion

**Status:** Implemented
**Updated:** 2026-04-21

The system shall allow a user to delete their stored telemetry records, with optional filtering by measurement type and a timestamp cutoff.

**Acceptance criteria:**
- Deleting with no filter removes all telemetry for the user.
- Deleting with a LOINC code filter removes only records for that code.
- Deleting with a timestamp cutoff removes only records older than the specified time.
- The response includes a count of deleted records.

---

## REQ-007 — Telemetry Retrieval by Measurement Type

**Status:** Implemented
**Updated:** 2026-04-21

The system shall allow a user to retrieve telemetry records filtered to a specific measurement type supplied as a path segment.

**Acceptance criteria:**
- Only records matching the specified measurement type are returned.
- The limit parameter constrains the number of returned records.
