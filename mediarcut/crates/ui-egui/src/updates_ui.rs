//! Software updates — completely disabled in mediarcut so official upstream FilmCraft update
//! banners, modal prompts, and background release checks never appear or overwrite mediarcut.

use serde_json::Value;

use crate::FilmcraftApp;

pub(crate) struct Runtime {
    pub(crate) manual_window_open: bool,
}

impl Default for Runtime {
    fn default() -> Self {
        Self { manual_window_open: false }
    }
}

impl FilmcraftApp {
    /// Upstream update checks are permanently off in mediarcut.
    #[cfg(not(target_arch = "wasm32"))]
    pub fn set_startup_update_check(&mut self, _on: bool) {
        self.updates_rt.manual_window_open = false;
    }
}

pub(crate) fn check(app: &mut FilmcraftApp) -> Result<Value, String> {
    app.updates_rt.manual_window_open = false;
    Err("mediarcut updates are managed by Jarvis / mediar runtime, not upstream FilmCraft releases".into())
}

pub(crate) fn tick(app: &mut FilmcraftApp, ctx: &egui::Context) {
    let _ = (app, ctx);
}

pub(crate) fn show(app: &mut FilmcraftApp, ctx: &egui::Context) {
    let _ = (app, ctx);
}

pub(crate) fn exiting(app: &mut FilmcraftApp) {
    let _ = app;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn updates_are_permanently_disabled_in_mediarcut() {
        let mut app = FilmcraftApp::new(filmcraft_engine::Session::default());
        #[cfg(not(target_arch = "wasm32"))]
        app.set_startup_update_check(true);
        assert!(!app.updates_rt.manual_window_open);
        assert!(check(&mut app).is_err());
        let ctx = egui::Context::default();
        let mut out = ctx.run_ui(egui::RawInput::default(), |ui| {
            tick(&mut app, ui.ctx());
            show(&mut app, ui.ctx());
        });
        out.textures_delta.clear();
        assert!(!app.updates_rt.manual_window_open);
        exiting(&mut app);
    }
}
