//! Run one SBML manifest on one input file, without the platform:
//!
//!     cargo run --release -p hdt-sbml --example run_manifest -- <manifest.json> <input.json>
//!
//! Prints the outputs as JSON, and what the run cost on stderr.
use std::path::Path;

fn main() -> anyhow::Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [manifest, input] = args.as_slice() else { anyhow::bail!("give a manifest and an input file") };
    let read = |path: &Path| -> anyhow::Result<serde_json::Value> {
        Ok(serde_json::from_str(&std::fs::read_to_string(path)?)?)
    };
    let manifest = Path::new(manifest);
    let mut spec = read(manifest)?["executable"]["sbml"].take();
    let document = spec["document_path"].as_str().unwrap_or("model.xml");
    let document = std::fs::read_to_string(manifest.with_file_name(document))?;
    spec["document"] = document.into();
    let (outputs, stages) = hdt_sbml::run_sbml(&spec, &read(Path::new(input))?, "example", 0)?;
    println!("{}", serde_json::to_string(&outputs)?);
    eprintln!("{}", serde_json::to_string(&stages)?);
    Ok(())
}
