//! mediar line: Agent panel (mediar step 0 B). The panel only reserves its area: every frame it
//! records its rectangle in egui's temporary data under [`AGENT_RECT_ID`]. The desktop app (which
//! owns the webview that shows the agent chat) reads it at the end of the frame, places the webview
//! there, and hides the webview in a frame where the panel is not drawn. Without an agent
//! (`MEDIAR_AGENT_URL` unset) the placeholder text below stays visible.

use egui::{Align2, FontId, Id, Rect};

use crate::FilmcraftApp;

/// Key of the panel rectangle (in egui points) in the egui context's temporary data.
pub const AGENT_RECT_ID: &str = "mediar-agent-panel-rect";

pub fn show(app: &mut FilmcraftApp, ui: &mut egui::Ui, rect: Rect) {
    ui.ctx().data_mut(|d| d.insert_temp(Id::unique(AGENT_RECT_ID), rect));
    let t = app.tokens;
    ui.painter().text(rect.center(), Align2::CENTER_CENTER, "Agent: set MEDIAR_AGENT_URL to chat here", FontId::proportional(13.0), t.text_dim);
    app.auto.add("agent.panel", rect, "Agent");
}
