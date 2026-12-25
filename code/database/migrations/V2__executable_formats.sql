-- Second executable format: 'sbml' alongside 'docker'.
-- See documentation/v4/executable-formats.md §4 (Storage).
--
-- An sbml executable is a *document*, not an image, so executable_version gains
-- the format discriminator and three artifact columns, and image_uri becomes
-- nullable. The document lives in the database on purpose: it is small
-- (10 kB – 2 MB), it must be versioned exactly like the rest of the executable
-- version, and every runner replica has to reach it without a shared volume.
--
-- Purely additive: every existing row is a docker executable, which is what the
-- column default says, so no data migration is needed. Written with IF NOT
-- EXISTS / IF EXISTS so a partially applied attempt can be re-run.

ALTER TABLE public.executable_version
    ADD COLUMN IF NOT EXISTS format            varchar(32)  NOT NULL DEFAULT 'docker',
    ADD COLUMN IF NOT EXISTS artifact          jsonb,
    ADD COLUMN IF NOT EXISTS artifact_document text,
    ADD COLUMN IF NOT EXISTS artifact_checksum varchar(128);

COMMENT ON COLUMN public.executable_version.format IS
    'Execution format of this version: docker (image_uri) | sbml (artifact_document).';
COMMENT ON COLUMN public.executable_version.artifact IS
    'Format-specific spec minus the document: simulation, parameters, derived, outputs, provenance.';
COMMENT ON COLUMN public.executable_version.artifact_document IS
    'The model document itself (SBML XML for format = sbml).';
COMMENT ON COLUMN public.executable_version.artifact_checksum IS
    'sha256:<hex> of artifact_document, computed on upload; the runner''s compiled-model cache key.';

ALTER TABLE public.executable_version
    ALTER COLUMN image_uri DROP NOT NULL;

-- Keep the two formats honest: a docker version must name an image, any other
-- format must carry a document. Dropped first so a re-run replaces it cleanly
-- (ADD CONSTRAINT has no IF NOT EXISTS).
ALTER TABLE public.executable_version
    DROP CONSTRAINT IF EXISTS ck_executable_version_format_artifact;

ALTER TABLE public.executable_version
    ADD CONSTRAINT ck_executable_version_format_artifact CHECK (
        (format = 'docker' AND image_uri IS NOT NULL)
        OR (format <> 'docker' AND artifact_document IS NOT NULL)
    );
