//! The History panel menu: `history.deleteRedoable` (Delete Redoable Actions) forgets the steps
//! Redo would bring back, and `history.clear` (Clear History) forgets every step. Neither one
//! changes the project or its unsaved state.

use serde_json::json;

use crate::Session;

/// The demo project with three labeled edits, then two of them undone.
fn three_edits_two_undone() -> Session {
    let mut s = Session::default();
    s.execute("file.openDemoProject", json!({})).unwrap();
    for name in ["A", "B", "C"] {
        s.execute("file.newBin", json!({"name": name})).unwrap();
    }
    s.execute("edit.undo", json!({})).unwrap();
    s.execute("edit.undo", json!({})).unwrap();
    s
}

#[test]
fn delete_redoable_actions_forgets_the_undone_steps_only() {
    let mut s = three_edits_two_undone();
    let before = s.execute("history.list", json!({})).unwrap();
    assert_eq!(before["redo"].as_array().unwrap().len(), 2, "{before}");
    let project = s.project.clone();
    let dirty = s.is_dirty();

    let r = s.execute("history.deleteRedoable", json!({})).unwrap();
    assert_eq!(r, json!({"deleted": 2}));
    let after = s.execute("history.list", json!({})).unwrap();
    assert_eq!(after["undo"], before["undo"], "the steps Undo takes back stay");
    assert_eq!(after["redo"], json!([]));
    assert_eq!(*s.project, *project, "the project does not change");
    assert_eq!(s.is_dirty(), dirty);
    assert!(s.execute("edit.redo", json!({})).is_err(), "nothing is left to redo");
    // Undo still takes back the step before
    s.execute("edit.undo", json!({})).unwrap();
    // with nothing to redo the command is disabled
    s.history.redo.clear();
    assert!(s.execute("history.deleteRedoable", json!({})).is_err());
}

#[test]
fn clear_history_forgets_every_step_and_keeps_the_project() {
    let mut s = three_edits_two_undone();
    let undo = s.history.undo.len();
    assert!(undo > 0);
    let project = s.project.clone();
    let dirty = s.is_dirty();

    let r = s.execute("history.clear", json!({})).unwrap();
    assert_eq!(r, json!({"deleted": undo + 2}));
    assert_eq!(s.execute("history.list", json!({})).unwrap(), json!({"undo": [], "redo": []}));
    assert_eq!(*s.project, *project, "the project does not change");
    assert_eq!(s.is_dirty(), dirty);
    assert!(s.execute("edit.undo", json!({})).is_err());
    assert!(s.execute("history.clear", json!({})).is_err(), "an empty history has nothing to clear");

    // a new edit starts a new history and can be undone
    s.execute("file.newBin", json!({"name": "D"})).unwrap();
    assert_eq!(s.history.undo.len(), 1);
    s.execute("edit.undo", json!({})).unwrap();
    assert_eq!(*s.project, *project);
}

/// The command ids stored with the undo and redo steps, oldest first.
fn origins(s: &Session) -> (Vec<Option<&str>>, Vec<Option<&str>>) {
    (s.history.undo.iter().map(|h| h.2.as_deref()).collect(), s.history.redo.iter().map(|h| h.2.as_deref()).collect())
}

/// Rename the project's root bin: an undoable edit made without a command.
fn rename(s: &mut Session, name: &str) -> crate::Result<()> {
    s.edit("Rename", |p, _| {
        p.root.name = name.to_string();
        Ok(())
    })
}

/// Each undo step keeps the id of the command that made it (the History panel draws its icon),
/// through undo and redo, the history limit, merged and grouped steps. An edit made outside a
/// command has none.
#[test]
fn undo_steps_keep_the_command_that_made_them() {
    let mut s = Session::default();
    s.execute("file.openDemoProject", json!({})).unwrap();
    s.history.clear();
    s.execute("file.newBin", json!({"name": "A"})).unwrap();
    s.execute("markers.add", json!({})).unwrap();
    assert_eq!(origins(&s), (vec![Some("file.newBin"), Some("markers.add")], vec![]));

    s.execute("edit.undo", json!({})).unwrap();
    assert_eq!(origins(&s), (vec![Some("file.newBin")], vec![Some("markers.add")]), "undo keeps the command");
    s.execute("edit.undo", json!({})).unwrap();
    s.execute("edit.redo", json!({})).unwrap();
    s.execute("edit.redo", json!({})).unwrap();
    assert_eq!(origins(&s), (vec![Some("file.newBin"), Some("markers.add")], vec![]), "redo keeps the command");

    rename(&mut s, "Direct").unwrap();
    assert_eq!(origins(&s).0.last(), Some(&None), "an edit outside a command has no command");
    assert_eq!(s.command_origin, None, "the command is forgotten when it ends");

    s.history.limit = 3;
    s.execute("file.newBin", json!({"name": "B"})).unwrap();
    assert_eq!(origins(&s).0, vec![Some("markers.add"), None, Some("file.newBin")], "the oldest step goes, the rest keep theirs");

    s.command_origin = Some("test.merged".into());
    for name in ["M1", "M2"] {
        s.edit_merged("Merged", "merge-key", |p, _| {
            p.root.name = name.to_string();
            Ok(())
        })
        .unwrap();
    }
    assert_eq!(origins(&s).0.last(), Some(&Some("test.merged")), "a merged step keeps its command");

    s.command_origin = Some("test.group".into());
    let steps = s.history.undo.len();
    s.edit_group("Group", |s| {
        rename(s, "G1")?;
        rename(s, "G2")
    })
    .unwrap();
    s.command_origin = None;
    assert_eq!(s.history.undo.len(), steps, "the group is one step and the limit drops the oldest");
    assert_eq!(origins(&s).0.last(), Some(&Some("test.group")), "a grouped step keeps its command");
    assert_eq!(s.history.undo.last().map(|h| h.0.as_str()), Some("Group"));
}

#[test]
fn history_commands_ignore_unexpected_parameters() {
    for p in [json!(null), json!([1, 2]), json!({"deleted": -1}), json!("x")] {
        let mut s = three_edits_two_undone();
        let undo = s.history.undo.len();
        assert_eq!(s.execute("history.deleteRedoable", p.clone()).unwrap(), json!({"deleted": 2}), "{p}");
        assert_eq!(s.history.undo.len(), undo, "{p}");
        assert_eq!(s.execute("history.clear", p.clone()).unwrap(), json!({"deleted": undo}), "{p}");
        assert_eq!(s.execute("history.list", json!({})).unwrap(), json!({"undo": [], "redo": []}), "{p}");
    }
}

/// mediar: `history.beginGroup` … `history.endGroup` folds the steps of several commands into one
/// step with the group's label; one Undo takes them all back and one Redo brings them back.
#[test]
fn an_undo_group_spanning_commands_is_one_step() {
    let mut s = Session::default();
    s.execute("file.openDemoProject", json!({})).unwrap();
    let before = s.project.clone();
    let undo = s.history.undo.len();
    assert_eq!(s.execute("history.beginGroup", json!({"label": "mediar: 改时间"})).unwrap(), json!({"open": "mediar: 改时间"}));
    assert_eq!(s.execute("history.list", json!({})).unwrap()["openGroup"], json!("mediar: 改时间"));
    for name in ["A", "B", "C"] {
        s.execute("file.newBin", json!({"name": name})).unwrap();
    }
    assert_eq!(s.execute("history.endGroup", json!({})).unwrap(), json!({"folded": 3}));
    let list = s.execute("history.list", json!({})).unwrap();
    assert_eq!(list["undo"].as_array().unwrap().len(), undo + 1, "{list}");
    assert_eq!(list["undo"].as_array().unwrap().last(), Some(&json!("mediar: 改时间")));
    assert!(list.get("openGroup").is_none(), "no group is open any more: {list}");
    let after = s.project.clone();
    s.execute("edit.undo", json!({})).unwrap();
    assert_eq!(*s.project, *before, "one Undo takes back the whole group");
    s.execute("edit.redo", json!({})).unwrap();
    assert_eq!(*s.project, *after, "one Redo brings it back");
}

/// mediar: `history.cancelGroup` takes back every step made since the group began, and the redo
/// steps from before the group come back as they were.
#[test]
fn cancelling_an_undo_group_restores_the_project_and_history() {
    let mut s = three_edits_two_undone();
    let project = s.project.clone();
    let list = s.execute("history.list", json!({})).unwrap();
    s.execute("history.beginGroup", json!({"label": "group"})).unwrap();
    s.execute("file.newBin", json!({"name": "X"})).unwrap();
    s.execute("file.newBin", json!({"name": "Y"})).unwrap();
    assert_eq!(s.execute("history.cancelGroup", json!({})).unwrap(), json!({"cancelled": 2}));
    assert_eq!(*s.project, *project, "the project is as it was when the group began");
    assert_eq!(s.execute("history.list", json!({})).unwrap(), list, "both histories are as they were");
    // a group with no steps folds nothing and leaves the history alone
    s.execute("history.beginGroup", json!({"label": "empty"})).unwrap();
    assert_eq!(s.execute("history.endGroup", json!({})).unwrap(), json!({"folded": 0}));
    assert_eq!(s.execute("history.list", json!({})).unwrap(), list);
}

/// mediar: groups do not nest, ending or cancelling without a group is an error, and a group keeps
/// every step while it is open but the limit applies again when it ends.
#[test]
fn undo_groups_refuse_bad_use_and_respect_the_limit() {
    let mut s = Session::default();
    s.execute("file.openDemoProject", json!({})).unwrap();
    assert!(s.execute("history.endGroup", json!({})).is_err(), "no group is open");
    assert!(s.execute("history.cancelGroup", json!({})).is_err(), "no group is open");
    for p in [json!({}), json!({"label": ""}), json!({"label": "   "}), json!({"label": 5}), json!(null), json!([1])] {
        assert!(s.execute("history.beginGroup", p.clone()).is_err(), "{p}");
        assert!(s.history.group.is_none(), "a refused group is not opened: {p}");
    }
    s.history.limit = 3;
    s.execute("history.beginGroup", json!({"label": "big"})).unwrap();
    assert!(s.execute("history.beginGroup", json!({"label": "inner"})).is_err(), "groups do not nest");
    for i in 0..5 {
        s.execute("file.newBin", json!({"name": format!("B{i}")})).unwrap();
    }
    assert_eq!(s.history.undo.len(), 5, "an open group keeps every step, past the limit");
    assert_eq!(s.execute("history.endGroup", json!({})).unwrap(), json!({"folded": 5}));
    assert_eq!(s.history.limit, 3, "the limit is back");
    assert_eq!(s.history.undo.len(), 1);
    // a long label is cut, not refused
    let long = "长".repeat(500);
    s.execute("history.beginGroup", json!({"label": long})).unwrap();
    assert_eq!(s.history.group.as_ref().map(|g| g.label.chars().count()), Some(200));
    s.execute("history.cancelGroup", json!({})).unwrap();
}
