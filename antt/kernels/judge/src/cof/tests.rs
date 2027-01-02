// Copyright 2026 The Rattle contributors
// SPDX-License-Identifier: Apache-2.0

//! `equivalent` against the two implications, which it was before it looked at operands. And what the kernel says of
//! cofibrations against truth tables, which share no code with it.

use super::*;
use crate::globals::{Decl, Globals, Item, Mentions, Symbol};
use crate::held::install_symbol;
use crate::limit::Meter;
use crate::machine::Memory;
use crate::reads::Noted;
use crate::term::{Node, Pen};
use std::sync::atomic::AtomicU32;

/// SplitMix64, below `n`.
fn below(seed: &mut u64, n: usize) -> usize {
    *seed = seed.wrapping_add(0x9e37_79b9_7f4a_7c15);
    let z = (*seed ^ (*seed >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
    let z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
    ((z ^ (z >> 31)) % n as u64) as usize
}

#[derive(Clone, PartialEq)]
enum Form {
    /// ⊤, ⊥, a variable or a symbol
    Imm(Val),
    Eq(Val, Val),
    /// a conjunction, or else a disjunction
    Of(bool, Box<Form>, Box<Form>),
}

fn of(and: bool, a: Form, b: Form) -> Form {
    Form::Of(and, a.into(), b.into())
}

fn leaf(seed: &mut u64, symbols: &[Val]) -> Form {
    // (atoms with a bit of their own and atoms that share one; of 𝔽 from `EXACT` on the odd, of 𝕀 the even)
    let dims = [0, 1, 2, EXACT, EXACT + 2].map(Val::dim);
    let ends = [Val::ZERO, Val::ONE];
    let vars = [3, EXACT + 1].map(|x| Val::imm(Imm::CofVar, x));
    match below(seed, 16) {
        0 => Form::Imm([Val::TOP, Val::BOT][below(seed, 2)]),
        1 | 2 => Form::Imm(vars[below(seed, 2)]),
        3 | 4 if !symbols.is_empty() => Form::Imm(symbols[below(seed, symbols.len())]),
        5 => Form::Eq(dims[below(seed, 5)], dims[below(seed, 5)]),
        _ => Form::Eq(dims[below(seed, 5)], ends[below(seed, 2)]),
    }
}

fn form(seed: &mut u64, depth: usize, symbols: &[Val]) -> Form {
    if depth == 0 || below(seed, 4) == 0 {
        return leaf(seed, symbols);
    }
    let a = form(seed, depth - 1, symbols);
    let b = form(seed, depth - 1, symbols);
    of(below(seed, 2) == 0, a, b)
}

fn operands(f: &Form, and: bool, all: &mut Vec<Form>) {
    match f {
        Form::Of(it, a, b) if *it == and => {
            operands(a, and, all);
            operands(b, and, all);
        }
        _ => all.push(f.clone()),
    }
}

/// A tree of one connective over these, in this order, grouped at random.
fn grouped(seed: &mut u64, and: bool, all: &[Form]) -> Form {
    if let [one] = all {
        return one.clone();
    }
    let at = 1 + below(seed, all.len() - 1);
    let a = grouped(seed, and, &all[..at]);
    let b = grouped(seed, and, &all[at..]);
    of(and, a, b)
}

/// The operands in another order and grouping, some twice. `deep`: those inside them too.
fn reordered(seed: &mut u64, and: bool, mut all: Vec<Form>, deep: bool) -> Form {
    for f in &mut all {
        if let Form::Of(it, ..) = *f
            && deep
        {
            let mut inner = Vec::new();
            operands(f, it, &mut inner);
            *f = reordered(seed, it, inner, deep);
        }
    }
    for _ in 0..below(seed, 3) {
        all.push(all[below(seed, all.len())].clone());
    }
    for k in (1..all.len()).rev() {
        all.swap(k, below(seed, k + 1));
    }
    grouped(seed, and, &all)
}

fn made(m: &mut Machine, f: &Form) -> Val {
    match *f {
        Form::Imm(v) => v,
        Form::Eq(r, s) => m.cof_eq(r, s),
        Form::Of(and, ref a, ref b) => {
            let [a, b] = [a, b].map(|f| made(m, f));
            if and { m.cof_and(a, b) } else { m.cof_or(a, b) }
        }
    }
}

struct Said {
    holds: bool,
    work: u64,
    reads: Noted,
}

/// In a task of its own, so that neither way finds what the other kept.
fn said(m: &mut Machine, [a, b]: [&Form; 2], allowance: Option<u32>, old: bool) -> Said {
    m.begin(u64::MAX, u64::MAX, 0);
    let [a, b] = [a, b].map(|f| made(m, f));
    if let Some(left) = allowance {
        m.conv.cof_factor_probe_left = left;
    }
    let before = m.meter.spent();
    let holds = match old {
        true => m.entails(a, b) && m.entails(b, a),
        false => m.equivalent(a, b),
    };
    Said {
        holds,
        work: m.meter.spent() - before,
        reads: m.reads.noted(),
    }
}

/// The same answer and reads; and the same work, or a yes for none. Whether it was such a yes.
fn agree(m: &mut Machine, pair: [&Form; 2], allowance: Option<u32>) -> (bool, bool) {
    let new = said(m, pair, allowance, false);
    let old = said(m, pair, None, true);
    assert_eq!(new.holds, old.holds);
    assert_eq!(new.reads, old.reads);
    let spared = new.holds && new.work == 0 && old.work > 0;
    assert!(spared || new.work == old.work);
    (new.holds, spared)
}

fn symbols(g: &Globals) -> [Val; 2] {
    [0, 1].map(|outer| {
        let id = g.new_id();
        let bound = g.terms.build(&mut Pen::default()).mk(Node::Top);
        let (rank, derived) = Default::default();
        let symbol = Symbol {
            bound,
            rank,
            derived,
        };
        install_symbol(g, &mut Meter::default(), &symbol).expect("a symbol");
        g.put(
            id,
            Item {
                outer: AtomicU32::new(outer),
                mentions: Mentions::new(&[], &[], false),
                flags: crate::term::SYM,
                decl: Decl::Symbol(symbol),
            },
        );
        Val::imm(Imm::Symbol, id.0)
    })
}

/// Pairs that are reordered, reordered and then changed, or drawn apart. With how many held, did not, and were spared.
fn compare(seed: u64, cases: usize, with_symbols: bool) -> [usize; 3] {
    let (g, memory) = (Globals::new(1 << 20), Memory::new(1 << 22).expect("room"));
    let symbols = symbols(&g);
    let symbols = if with_symbols { &symbols[..] } else { &[] };
    let (mut m, mut seed) = (Machine::new(&g, &memory), seed);
    let mut counts = [0; 3];
    for case in 0..cases {
        let and = below(&mut seed, 2) == 0;
        let many = 2 + below(&mut seed, 5);
        let mut all = Vec::from_iter((0..many).map(|_| form(&mut seed, 2, symbols)));
        let a = grouped(&mut seed, and, &all);
        let mut other = and;
        match case % 8 {
            0..=2 => {}
            3 => _ = all.remove(below(&mut seed, all.len())),
            4 => all.push(leaf(&mut seed, symbols)),
            5 => {
                let at = below(&mut seed, all.len());
                all[at] = form(&mut seed, 2, symbols);
            }
            6 => other = !and,
            _ => all = vec![form(&mut seed, 4, symbols)],
        }
        let b = reordered(&mut seed, other, all, case % 8 == 2);
        for pair in [[&a, &b], [&b, &a]] {
            let (holds, spared) = agree(&mut m, pair, None);
            counts[usize::from(!holds)] += 1;
            counts[2] += usize::from(spared);
            let few = below(&mut seed, 24) as u32;
            assert_eq!(agree(&mut m, pair, Some(few)).0, holds);
        }
    }
    counts
}

#[test]
fn equivalence_is_the_two_implications() {
    let [yes, no, spared] = compare(1, 6000, false);
    assert!(yes > 3000 && no > 1000, "{yes} {no}");
    assert!(cfg!(antt_plain_way) || spared > 2000, "{spared}");
}

#[test]
fn with_symbols_the_reads_are_those_of_the_two_implications() {
    let [yes, no, spared] = compare(2, 3000, true);
    assert!(yes > 1500 && no > 500, "{yes} {no}");
    // (some pairs name no symbol)
    assert!(cfg!(antt_plain_way) || spared > 0);
}

/// Forty two-way disjunctions have 2⁴⁰ clauses, more than the implications may make.
#[test]
#[cfg(not(antt_plain_way))]
fn many_reordered_factors_are_not_multiplied_out() {
    let (g, memory) = (Globals::new(1 << 16), Memory::new(1 << 22).expect("room"));
    let mut m = Machine::new(&g, &memory);
    let dim = |x, end| Form::Eq(Val::dim(x), end);
    let mut all =
        Vec::from_iter((0..40).map(|x| of(false, dim(2 * x, Val::ZERO), dim(2 * x, Val::ONE))));
    let mut seed = 3;
    let a = grouped(&mut seed, true, &all);
    all.reverse();
    let b = grouped(&mut seed, true, &all);
    let new = said(&mut m, [&a, &b], None, false);
    assert!(new.holds && new.work == 0);
}

/// A place for each dimension, where 0 and 1 are the ends and the others points of which nothing is known; and which
/// cofibration variables and which symbols hold.
#[derive(Clone, Copy)]
struct World {
    dims: [(Val, usize); 5],
    vars: [(Val, bool); 2],
    symbols: [(Val, bool); 2],
}

/// What a form says there, by the book: nothing of the kernel is asked.
fn truth(f: &Form, w: &World) -> bool {
    let place = |r: Val| match r {
        Val::ZERO => 0,
        Val::ONE => 1,
        _ => w.dims.iter().find(|e| e.0 == r).expect("a dimension").1,
    };
    match *f {
        Form::Imm(Val::TOP) => true,
        Form::Imm(Val::BOT) => false,
        Form::Imm(v) => {
            let mut known = w.vars.iter().chain(&w.symbols);
            known.find(|e| e.0 == v).expect("a variable or a symbol").1
        }
        Form::Eq(r, s) => place(r) == place(s),
        Form::Of(true, ref a, ref b) => truth(a, w) && truth(b, w),
        Form::Of(false, ref a, ref b) => truth(a, w) || truth(b, w),
    }
}

/// Every world up to the names of the points that are neither 0 nor 1.
fn worlds(symbols: [Val; 2]) -> Vec<World> {
    let names = [0, 1, 2, EXACT, EXACT + 2].map(Val::dim);
    let mut places = vec![(vec![], 2)];
    for _ in names {
        places = Vec::from_iter(places.iter().flat_map(|(at, next): &(Vec<usize>, usize)| {
            (0..=*next).map(|p| ([&at[..], &[p]].concat(), *next.max(&(p + 1))))
        }));
    }
    let mut all = Vec::new();
    for (at, _) in places {
        for bits in 0..16 {
            let on = |k: usize| bits >> k & 1 == 1;
            all.push(World {
                dims: std::array::from_fn(|k| (names[k], at[k])),
                vars: [
                    (Val::imm(Imm::CofVar, 3), on(0)),
                    (Val::imm(Imm::CofVar, EXACT + 1), on(1)),
                ],
                symbols: [(symbols[0], on(2)), (symbols[1], on(3))],
            });
        }
    }
    all
}

/// `entails`, `equivalent` and `for_all` against a judge that shares no code with them. One form entails another exactly
/// when no world has the first without the second.
#[test]
fn the_answers_are_those_of_the_truth_tables() {
    let (g, memory) = (Globals::new(1 << 20), Memory::new(1 << 22).expect("room"));
    let symbols = symbols(&g);
    let all = worlds(symbols);
    let (mut m, mut seed, mut counts) = (Machine::new(&g, &memory), 4, [0; 4]);
    for case in 0..1500 {
        let depth = 1 + case % 4;
        let [a, b] = [0; 2].map(|_| form(&mut seed, depth, &symbols));
        // (by chance few pairs entail one another)
        let b = match case % 3 {
            0 => b,
            1 => of(false, b, a.clone()),
            _ => {
                let mut parts = Vec::new();
                operands(&a, true, &mut parts);
                parts.swap_remove(below(&mut seed, parts.len()))
            }
        };
        m.begin(u64::MAX, u64::MAX, 0);
        let [x, y] = [&a, &b].map(|f| made(&mut m, f));
        let said = [m.entails(x, y), m.entails(y, x), m.equivalent(x, y)];
        let there = all.iter().all(|w| !truth(&a, w) || truth(&b, w));
        let back = all.iter().all(|w| !truth(&b, w) || truth(&a, w));
        assert_eq!(said, [there, back, there && back]);
        counts[usize::from(there)] += 1;
        // ∀x.a holds where `a` does with x at a point of its own
        let x_at = below(&mut seed, 5);
        let dim = all[0].dims[x_at].0;
        let every = m.for_all(dim.atom().expect("a variable"), x);
        for (k, w) in all.iter().enumerate().filter(|(k, _)| k % 7 == case % 7) {
            let mut moved = *w;
            moved.dims[x_at].1 = 9;
            let want = truth(&a, &moved);
            assert_eq!(read(&m, every, w), want, "{k}");
            counts[2 + usize::from(want)] += 1;
        }
    }
    assert!(counts.iter().all(|&n| n > 200), "{counts:?}");
}

/// The truth of a cofibration that the kernel made.
fn read(m: &Machine, c: Val, w: &World) -> bool {
    fn back(m: &Machine, c: Val) -> Form {
        match m.cof_view(c) {
            Cof::Known(_) | Cof::Var(_) | Cof::Sym(_) => Form::Imm(c),
            Cof::Eq(r, s) => Form::Eq(r, s),
            Cof::And(a, b) => of(true, back(m, a), back(m, b)),
            Cof::Or(a, b) => of(false, back(m, a), back(m, b)),
        }
    }
    truth(&back(m, c), w)
}

/// A conjunction that is written back names its symbols by their ranks, so an answer that holds two rests on both.
#[test]
fn the_order_of_symbols_is_a_read_of_their_ranks() {
    let (g, memory) = (Globals::new(1 << 20), Memory::new(1 << 22).expect("room"));
    let [p, q] = symbols(&g);
    let mut m = Machine::new(&g, &memory);
    let mut ranks = |c: fn(&mut Machine, Val, Val) -> Val| {
        m.begin(u64::MAX, u64::MAX, 0);
        let c = c(&mut m, p, q);
        m.for_all(0, c);
        let noted = m.reads.noted();
        noted
            .iter()
            .filter(|&&r| r & 1 << Read::Rank as u32 != 0)
            .count()
    };
    assert_eq!(ranks(|m, p, q| m.cof_and(p, q)), 2);
    assert_eq!(ranks(|m, p, q| m.cof_or(p, q)), 0);
}
