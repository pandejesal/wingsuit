import { test } from "node:test"
import assert from "node:assert/strict"
import { matchInstant } from "./instant.mjs"

test("scroll grammar with default and explicit notches", () => {
  assert.deepEqual(matchInstant("scroll down"), { kind: "scroll", deltaY: 360 })
  assert.deepEqual(matchInstant("scroll up 2"), { kind: "scroll", deltaY: -240 })
  assert.deepEqual(matchInstant("please scroll down a little bit"), { kind: "scroll", deltaY: 120 })
})

test("tab and zoom are instant presses", () => {
  assert.deepEqual(matchInstant("next tab"), { kind: "press", key: "Control+Tab" })
  assert.deepEqual(matchInstant("previous tab"), { kind: "press", key: "Control+Shift+Tab" })
  assert.deepEqual(matchInstant("zoom in"), { kind: "press", key: "Control+Equal" })
  assert.deepEqual(matchInstant("zoom out"), { kind: "press", key: "Control+Minus" })
})

test("press chord passes through", () => {
  assert.equal(matchInstant("press ctrl+l").key, "Control+L")
})

test("type only takes literal text, not tasks", () => {
  assert.deepEqual(matchInstant('type "see you at 5"'), { kind: "type", text: "see you at 5" })
  assert.deepEqual(matchInstant("type hello"), { kind: "type", text: "hello" })
  assert.equal(matchInstant("type a reply to Anna"), null)
})

test("open takes bare hosts / URLs only", () => {
  assert.deepEqual(matchInstant("open example.com"), { kind: "open", url: "https://example.com" })
  assert.equal(matchInstant("open the settings and turn on dark mode"), null)
})

test("again repeats a recent scroll only", () => {
  const now = 100000
  assert.deepEqual(matchInstant("again", { lastScroll: { at: now - 3000, deltaY: 360 }, now }), { kind: "repeat", scale: 1, deltaY: 360 })
  assert.deepEqual(matchInstant("a little more", { lastScroll: { at: now - 3000, deltaY: 360 }, now }), { kind: "repeat", scale: 0.5, deltaY: 180 })
  assert.equal(matchInstant("again", { lastScroll: { at: now - 60000, deltaY: 360 }, now }), null)
  assert.equal(matchInstant("again", { now }), null)
})

test("task-like phrases are not instant", () => {
  assert.equal(matchInstant("find Jev in the directory and open his profile"), null)
  assert.equal(matchInstant("delete all the old drafts"), null)
})
