//! Runs a model packaged as a Docker image: put `/data/input.json` into a fresh container,
//! start it, wait, take `/data/output.json` out. No volume mounts, so it also works when the
//! runner is itself a container using the host's Docker socket.

use std::sync::Arc;
use std::time::{Duration, Instant};

use bollard::errors::Error as DockerError;
use bollard::models::ContainerCreateBody;
use bollard::query_parameters::{
    CreateContainerOptions, CreateImageOptionsBuilder, DownloadFromContainerOptionsBuilder, LogsOptionsBuilder,
    RemoveContainerOptionsBuilder, UploadToContainerOptionsBuilder, WaitContainerOptions,
};
use bollard::Docker;
use futures_util::{StreamExt, TryStreamExt};
use hdt_shared::json::{Get, Obj};
use hdt_shared::{anyhow, bail, config, log, Context, Map, Result, Value};
use tokio::sync::Mutex;
use tokio::task::JoinSet;

const TIMEOUT: Duration = Duration::from_secs(300);

#[derive(Clone)]
pub struct DockerRuntime {
    docker: Docker,
    /// The host's Docker daemon cannot resolve `executable_registry` (an underscore is not
    /// valid in a registry host name), so deployments name an address it can reach.
    registry_host: String,
    removals: Arc<Mutex<JoinSet<()>>>,
}

/// How long each stage of a run took, in milliseconds.
struct Stages {
    ms: Obj,
    since: Instant,
}

impl Stages {
    fn mark(&mut self, stage: &str) {
        self.ms.insert(stage.to_owned(), (self.since.elapsed().as_millis() as u64).into());
        self.since = Instant::now();
    }
}

impl DockerRuntime {
    pub fn from_env() -> Result<Self> {
        Ok(DockerRuntime {
            docker: Docker::connect_with_defaults().context("cannot use the Docker socket")?,
            registry_host: config::var("EXECUTABLE_REGISTRY_HOST", ""),
            removals: Arc::default(),
        })
    }

    /// Run a model and return its outputs and the stage timings.
    pub async fn run(&self, id: &str, spec: &Obj, inputs: &Value) -> Result<(Value, Obj)> {
        let image = spec.text("image_uri").ok_or_else(|| anyhow!("Model '{id}' has no image_uri configured"))?;
        let image = remap(image, &self.registry_host);
        let command: Vec<String> = spec.arr("execution_command").iter().map(plain).collect();
        let env = spec.obj("env_vars").into_iter().flatten().map(|(k, v)| format!("{k}={}", plain(v))).collect();
        log!("INFO", "executable_id={id} -> image={image} cmd={command:?}");

        let mut stages = Stages { ms: Map::new(), since: Instant::now() };
        let body = ContainerCreateBody {
            image: Some(image.clone()),
            cmd: (!command.is_empty()).then_some(command),
            env: Some(env),
            ..Default::default()
        };
        // Creating the container is itself the check that the image is here.
        let mut created = self.docker.create_container(None::<CreateContainerOptions>, body.clone()).await;
        stages.ms.insert("image_check_ms".into(), 0.into());
        stages.ms.insert("image_pull_ms".into(), 0.into());
        if matches!(created, Err(DockerError::DockerResponseServerError { status_code: 404, .. })) {
            stages.mark("image_check_ms");
            log!("INFO", "pulling {image} ...");
            self.pull(&image).await.with_context(|| format!("pulling {image}"))?;
            stages.mark("image_pull_ms");
            created = self.docker.create_container(None::<CreateContainerOptions>, body).await;
        }
        let container = created?.id;
        stages.mark("create_ms");
        let result = tokio::time::timeout(TIMEOUT + Duration::from_secs(30), self.execute(&container, inputs, &mut stages)).await;
        self.remove(container).await;
        let outputs = result.map_err(|_| anyhow!("Docker stopped responding"))??;
        Ok((outputs, stages.ms))
    }

    async fn execute(&self, container: &str, inputs: &Value, stages: &mut Stages) -> Result<Value> {
        let options = UploadToContainerOptionsBuilder::default().path("/").build();
        let archive = bollard::body_full(input_archive(inputs)?.into());
        self.docker.upload_to_container(container, Some(options), archive).await?;
        stages.mark("io_put_ms");
        self.docker.start_container(container, None).await?;
        stages.mark("start_ms");
        let exit = tokio::time::timeout(TIMEOUT, self.docker.wait_container(container, None::<WaitContainerOptions>).next())
            .await
            .map_err(|_| anyhow!("Container did not finish within {}s", TIMEOUT.as_secs()))?;
        let code = match exit {
            Some(Ok(r)) => r.status_code,
            Some(Err(DockerError::DockerContainerWaitError { code, .. })) => code,
            Some(Err(e)) => return Err(e.into()),
            None => bail!("Docker did not report how the container ended"),
        };
        stages.mark("exec_ms");
        if code != 0 {
            let logs = self.logs(container).await.unwrap_or_default();
            bail!(if logs.is_empty() { format!("Container exited {code}") } else { logs });
        }
        let options = DownloadFromContainerOptionsBuilder::default().path("/data/output.json").build();
        let archive: Vec<u8> = self
            .docker
            .download_from_container(container, Some(options))
            .try_fold(Vec::new(), |mut all, chunk| async move {
                all.extend_from_slice(&chunk);
                Ok(all)
            })
            .await
            .map_err(|e| match e {
                DockerError::DockerResponseServerError { status_code: 404, .. } => {
                    anyhow!("Container did not produce /data/output.json")
                }
                e => e.into(),
            })?;
        let outputs = read_output(&archive)?;
        stages.mark("io_get_ms");
        Ok(outputs)
    }

    async fn pull(&self, image: &str) -> Result<()> {
        let (name, tag) = match image.rsplit_once(':') {
            Some((name, tag)) if !tag.contains('/') => (name, tag),
            _ => (image, "latest"),
        };
        let options = CreateImageOptionsBuilder::default().from_image(name).tag(tag).build();
        self.docker.create_image(Some(options), None, None).try_for_each(|_| async { Ok(()) }).await?;
        Ok(())
    }

    async fn logs(&self, container: &str) -> Result<String> {
        let options = LogsOptionsBuilder::default().stdout(true).stderr(true).build();
        let lines: Vec<_> = self.docker.logs(container, Some(options)).try_collect().await?;
        let text: Vec<u8> = lines.into_iter().flat_map(|l| l.into_bytes()).collect();
        Ok(String::from_utf8_lossy(&text).trim().to_owned())
    }

    /// Remove a finished container without making its result wait for that.
    async fn remove(&self, container: String) {
        let mut removals = self.removals.lock().await;
        while removals.try_join_next().is_some() {}
        while removals.len() >= 4 {
            removals.join_next().await;
        }
        let docker = self.docker.clone();
        removals.spawn(async move {
            let options = RemoveContainerOptionsBuilder::default().force(true).build();
            if let Err(e) = docker.remove_container(&container, Some(options)).await {
                log!("WARNING", "could not remove container {container}: {e}");
            }
        });
    }

    /// Wait for removals under way, before exiting.
    pub async fn finish(&self) {
        let mut removals = self.removals.lock().await;
        while removals.join_next().await.is_some() {}
    }
}

fn plain(v: &Value) -> String {
    v.as_str().map_or_else(|| v.to_string(), str::to_owned)
}

/// Replace the registry in an image reference with `host`, when one is configured.
fn remap(image: &str, host: &str) -> String {
    match image.find('/') {
        Some(slash) if !host.is_empty() => format!("{host}{}", &image[slash..]),
        _ => image.to_owned(),
    }
}

/// A tar with `data/input.json`.
fn input_archive(inputs: &Value) -> Result<Vec<u8>> {
    let mut tar = tar::Builder::new(Vec::new());
    let mut dir = tar::Header::new_gnu();
    dir.set_entry_type(tar::EntryType::Directory);
    dir.set_mode(0o755);
    dir.set_size(0);
    tar.append_data(&mut dir, "data/", std::io::empty())?;
    let body = serde_json::to_vec(inputs)?;
    let mut file = tar::Header::new_gnu();
    file.set_mode(0o644);
    file.set_size(body.len() as u64);
    tar.append_data(&mut file, "data/input.json", body.as_slice())?;
    Ok(tar.into_inner()?)
}

/// The JSON object in the first file of a tar. Python's `json` writes NaN and Infinity, which
/// are not JSON and cannot be stored, so those count as a failed run.
fn read_output(archive: &[u8]) -> Result<Value> {
    let mut tar = tar::Archive::new(archive);
    let entry = tar.entries()?.next().ok_or_else(|| anyhow!("Container did not produce /data/output.json"))??;
    let v: Value = serde_json::from_reader(std::io::BufReader::new(entry))
        .context("/data/output.json is not valid JSON (NaN and Infinity are not allowed)")?;
    if !v.is_object() {
        bail!("/data/output.json is not a JSON object");
    }
    Ok(v)
}

#[cfg(test)]
mod tests {
    use super::*;
    use hdt_shared::json;

    #[test]
    fn registry_is_remapped() {
        assert_eq!(remap("executable_registry:5000/m:1.0", "localhost:8005"), "localhost:8005/m:1.0");
        assert_eq!(remap("m:1.0", "localhost:8005"), "m:1.0");
        assert_eq!(remap("reg/m:1.0", ""), "reg/m:1.0");
    }

    #[test]
    fn archives_round_trip() {
        let tar_bytes = input_archive(&json!({"a": 1.5})).unwrap();
        let mut tar = tar::Archive::new(tar_bytes.as_slice());
        let names: Vec<_> = tar.entries().unwrap().map(|e| e.unwrap().path().unwrap().display().to_string()).collect();
        assert_eq!(names, ["data/", "data/input.json"]);
    }

    #[test]
    fn output_must_be_a_json_object() {
        let archive = |body: &[u8]| {
            let mut tar = tar::Builder::new(Vec::new());
            let mut h = tar::Header::new_gnu();
            h.set_size(body.len() as u64);
            tar.append_data(&mut h, "output.json", body).unwrap();
            tar.into_inner().unwrap()
        };
        assert_eq!(read_output(&archive(br#"{"x": 1}"#)).unwrap(), json!({"x": 1}));
        assert!(read_output(&archive(br#"{"x": NaN}"#)).unwrap_err().to_string().contains("not valid JSON"));
        assert!(read_output(&archive(b"[1]")).is_err());
        assert!(read_output(&tar::Builder::new(Vec::new()).into_inner().unwrap()).is_err());
    }
}
