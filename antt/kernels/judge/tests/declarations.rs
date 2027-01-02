// Copyright 2026 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

//! Declarations that break a rule of signatures, sent through the door. The fixtures on these rules don't come this far,
//! since the text's own reader refuses them first.

mod common;

const YES: u8 = 0;
const NO: u8 = 2;

const BELOW: &str = "data B : Type 0 where
  tt : B
  ff : B

";

/// The answer to a declaration of `D`, whose constructor `p` has this boundary.
fn with_boundary(faces: &str) -> u8 {
    let d = format!("data D : Type 0 where\n  c : (b : B) → D\n  p : (i : 𝕀) → D [{faces}]\n");
    let all = common::answers(&format!("{BELOW}{d}"), (1 << 28) - 1, (1 << 28) - 1);
    assert_eq!(all[0], ("B".into(), YES));
    all[1].1
}

/// S6: each face is one equation over the dimensions, not constant, and none is given twice.
#[test]
fn a_boundary_has_each_face_once() {
    assert_eq!(with_boundary("i = 0 ↦ c tt | i = 1 ↦ c tt"), YES);
    for faces in [
        "i = 0 ↦ c tt | i = 1 ↦ c tt | i = 0 ↦ c tt",
        "i = 0 ↦ c tt | 0 = 1 ↦ c ff",
        "i = 0 ↦ c tt | 1 = 1 ↦ c tt",
        "i = i ↦ c tt",
    ] {
        assert_eq!(with_boundary(faces), NO, "{faces}");
    }
}

/// S7: what a boundary takes from outside names nothing that the declaration declares.
#[test]
fn an_argument_in_a_boundary_keeps_off_the_declaration() {
    let with = |ty| format!("i = 0 ↦ c (let X : Type 0 = {ty} in tt) | i = 1 ↦ c tt");
    assert_eq!(with_boundary(&with("B")), YES);
    assert_eq!(with_boundary(&with("D")), NO);
}
