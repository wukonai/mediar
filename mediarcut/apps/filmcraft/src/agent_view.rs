//! mediar line: the agent chat (a harness web UI on a loopback URL that carries its token, read from
//! `MEDIAR_AGENT_URL`) in a child webview of the main window, placed over the Agent panel. The panel
//! (`filmcraft_ui_egui::panels::agent`) records its rectangle every frame; at the end of the frame this
//! module moves the webview there, or hides it in a frame where the panel was not drawn. Any failure
//! is logged and the panel keeps its placeholder: the editor never depends on the agent.

use std::cell::RefCell;
use std::sync::Arc;

use eframe::egui;
use filmcraft_ui_egui::panels::agent::AGENT_RECT_ID;

thread_local! {
    /// wry webviews are not `Send`: the webview and the end-of-pass callback both live on the UI thread.
    static VIEW: RefCell<Option<wry::WebView>> = const { RefCell::new(None) };
}

/// Create the hidden webview when `MEDIAR_AGENT_URL` is set.
pub fn install(cc: &eframe::CreationContext<'_>) {
    let Ok(url) = std::env::var("MEDIAR_AGENT_URL") else { return };
    let tiny = wry::Rect { position: wry::dpi::LogicalPosition::new(0, 0).into(), size: wry::dpi::LogicalSize::new(1, 1).into() };
    let builder = wry::WebViewBuilder::new().with_url(url).with_bounds(tiny).with_visible(false);
    // Extra WebView2 arguments for test harnesses (a remote-debugging port). wry always sets
    // AdditionalBrowserArguments, and then WebView2 ignores WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS.
    #[cfg(windows)]
    let builder = match std::env::var("MEDIAR_AGENT_BROWSER_ARGS") {
        Ok(extra) => {
            use wry::WebViewBuilderExtWindows;
            builder.with_additional_browser_args(format!("--disable-features=msWebOOUI,msPdfOOUI,msSmartScreenProtection {extra}"))
        }
        Err(_) => builder,
    };
    match builder.build_as_child(cc) {
        Ok(view) => {
            VIEW.with(|v| *v.borrow_mut() = Some(view));
            cc.egui_ctx.on_end_pass("mediar-agent-view", Arc::new(|ui| sync(ui.ctx())));
            log::info!("mediar: agent webview created");
        }
        Err(e) => log::warn!("mediar: agent webview unavailable: {e}"),
    }
}

/// Physical pixels from egui points; never casts NaN, infinity or a negative value.
fn px(points: f32, ppp: f32) -> i32 {
    let v = points * ppp;
    if v.is_finite() { v.round().clamp(0.0, 32_000.0) as i32 } else { 0 }
}

fn sync(ctx: &egui::Context) {
    let id = egui::Id::unique(AGENT_RECT_ID);
    let rect = ctx.data_mut(|d| {
        let r = d.get_temp::<egui::Rect>(id);
        d.remove::<egui::Rect>(id);
        r
    });
    let ppp = ctx.pixels_per_point();
    VIEW.with(|v| {
        let guard = v.borrow();
        let Some(view) = guard.as_ref() else { return };
        let result = match rect {
            Some(r) => {
                let bounds = wry::Rect {
                    position: wry::dpi::PhysicalPosition::new(px(r.min.x, ppp), px(r.min.y, ppp)).into(),
                    size: wry::dpi::PhysicalSize::new(px(r.width(), ppp).max(1) as u32, px(r.height(), ppp).max(1) as u32).into(),
                };
                view.set_bounds(bounds).and_then(|()| view.set_visible(true))
            }
            None => view.set_visible(false),
        };
        if let Err(e) = result {
            log::warn!("mediar: agent webview placement failed: {e}");
        }
    });
}
