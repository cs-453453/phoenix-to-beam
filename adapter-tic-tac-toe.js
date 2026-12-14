'use strict';

const jibo = require('jibo');
const timers = require('timers');
const BeSkill = require('@be/be-framework').BeSkill;
const model = require('./game');
const lifecycle = require('./view-lifecycle');

const LEVEL_NAMES = { easy: 'Easy', normal: 'Normal', hard: 'Hard' };
const LEVEL_HINTS = { easy: 'Just for fun', normal: 'A fair fight', hard: 'Jibo never loses' };
// Jibo's thinking beat before each move, varied between these bounds (ms).
const BEAT_MIN = 650, BEAT_MAX = 1050;
// Share of beats that also get a short self-speech "hmm" (audio only).
const HMM_CHANCE = 0.35;
const SPEAK_OPTIONS = { disableAutoRules: true, dispatchComplete: 'TTS' };
// 1280x720 canvas; every control rectangle stays inside the central circle
// (centre 640,360, radius 360). Straight-edged rectangles only.
const CELL_W = 138, CELL_H = 114, PITCH_X = 150, PITCH_Y = 126, BOARD_X = 421, BOARD_Y = 166;
// The game uses its own palette for marks, cells, and winning lines.
const DEFAULT_PALETTE = { background: 0x0B1820, surface: 0x172A35, surfaceSecondary: 0x10222C, text: 0xFFFFFF,
    mutedText: 0x9CC9D6, accent: 0x32A8BC, border: 0x7798A6, x: 0x5FD3E6, o: 0xF2B35B, win: 0xFFE27A };

// Glyphs from axis-aligned rectangles only (the archived renderer's rounded
// and rotated geometry is unreliable). X: two stepped diagonals. O: a
// square ring with notched corners. Both centred in a cell.
function drawX(g, cx, cy, size, color) {
    const steps = 9, block = size / steps, thick = block * 1.6;
    g.beginFill(color);
    for (let i = 0; i < steps; i++) {
        const x = cx - size / 2 + i * block, yDown = cy - size / 2 + i * block, yUp = cy + size / 2 - (i + 1) * block;
        g.drawRect(x - (thick - block) / 2, yDown - (thick - block) / 2, thick, thick);
        g.drawRect(x - (thick - block) / 2, yUp - (thick - block) / 2, thick, thick);
    }
    g.endFill();
}
function drawO(g, cx, cy, size, color) {
    const s = size, t = s * 0.17, n = s * 0.18, left = cx - s / 2, top = cy - s / 2;
    g.beginFill(color);
    g.drawRect(left + n, top, s - 2 * n, t); g.drawRect(left + n, top + s - t, s - 2 * n, t);
    g.drawRect(left, top + n, t, s - 2 * n); g.drawRect(left + s - t, top + n, t, s - 2 * n);
    // Corner steps round the ring off without curves.
    [[left + n * 0.5, top + n * 0.5], [left + s - n * 0.5 - t, top + n * 0.5], [left + n * 0.5, top + s - n * 0.5 - t], [left + s - n * 0.5 - t, top + s - n * 0.5 - t]]
        .forEach(corner => g.drawRect(corner[0], corner[1], t, t));
    g.endFill();
}
class TicTacToeSkill extends BeSkill {
    constructor() {
        super(...arguments);
        this.view = null; this.generation = 0; this.opened = false;
        this.timer = null; this.events = []; this.shapes = {}; this.leaving = false; this.closing = null; this.interrupted = false;
        // The last chosen level is remembered in memory only (never persisted).
        this.level = 'easy'; this.random = Math.random;
        this.session = null; this.game = null; this.screen = 'chooser'; this.screens = { chooser: [], game: [] };
        // Speech this skill started (native utterance sessions); recent lines.
        this.spoken = []; this.stopping = []; this.voice = {};
    }
    open(result, refresh) {
        // The native skill framework can recover from a failed close by
        // destroying its view. Only that confirmed teardown permits a fresh
        // game; a retained live view or pending cleanup still blocks reopening.
        if (this.view && this.view.state === 'destroyed' && this.closing && this.closing.finished) {
            this.view = null; this.game = null; this.shapes = {};
        }
        // A repeated native launch never starts a second view or discards a game.
        if (this.view) { if (this.opened) this.render(); return; }
        const generation = ++this.generation, views = jibo.face && jibo.face.views;
        // A new sitting: fresh score, the human opens, the level chooser first.
        this.session = new model.Session({ random: () => this.random(), level: this.level });
        this.game = null; this.screen = 'chooser'; this.palette = DEFAULT_PALETTE;
        this.opened = false; this.leaving = false; this.closing = null; this.interrupted = false;
        if (!views || !views.createView || !views.changeView || !global.PIXI) {
            this.exit({ noElementsOfSurprise: true }); return;
        }
        const view = views.createView('View', {
            viewConfig: { type: 'View', id: 'phoenix-tic-tac-toe', category: 'gui', ignoreSwipeDown: true, transitionStageOnly: true },
            componentConfigs: []
        });
        if (!view) { this.exit({ noElementsOfSurprise: true }); return; }
        lifecycle.prepareView(view);
        this.view = view;
        view.addAction(views.ActionData.CALLBACK, { callback: () => this.leave(generation) }, true, false, views.GESTURE.SWIPE_DOWN);
        // View has native transitions; addEyeTransitions belongs to MenuView.
        views.changeView({ addView: view, transitionOpen: views.TRANSITION.IN, transitionClose: views.TRANSITION.OUT }, () => {
            if (generation !== this.generation || this.view !== view) {
                if (!this.closing && views.currentView === view) views.changeView({ remove: true, transitionClose: views.TRANSITION.NONE });
                return;
            }
            if (this.leaving) return;
            this.opened = true;
            try {
                const jetstreamEvents = jibo.jetstream && jibo.jetstream.events;
                const systemEvents = jibo.system && jibo.system.events;
                [jetstreamEvents && jetstreamEvents.hjHeard, systemEvents && systemEvents.touchOn].forEach(event => {
                    if (!event || !event.on || !event.off) return;
                    const stop = () => this.leave(generation);
                    event.on(stop); this.events.push(() => event.off(stop));
                });
                // An overlay covering the game silences Jibo's line (optional).
                const process = views.events && views.events.process;
                if (process && process.on && process.off) {
                    const covered = () => { if (views.currentView !== view) this.stopSpeech(); };
                    process.on(covered); this.events.push(() => process.off(covered));
                }
                this.render();
            } catch (_) { this.leave(generation); }
        }, error => {
            if (error) this.log.warn('Tic-Tac-Toe view did not open', error);
            if (generation === this.generation && this.view === view) {
                this.stop(); this.leaving = true; this.exit({ noElementsOfSurprise: true });
            }
        }, () => {
            if (generation !== this.generation || this.view !== view || this.leaving) return;
            try { this.decorate(view, generation); this.render(); }
            catch (error) { this.log.warn('Tic-Tac-Toe could not draw the board', error); this.stop(); this.leaving = true; this.exit({ noElementsOfSurprise: true }); }
        });
    }
    active(generation) {
        const be = global.be;
        return generation === this.generation && this.opened && !this.leaving && !!this.view &&
            jibo.face.views.currentView === this.view && this.view.state !== 'destroyed' && !this.view.inputLocked &&
            !(jibo.face.views._viewProcess && jibo.face.views._viewProcess.active) && be && be.currentSkill === this;
    }
    // Chooser: a level starts a game; the choice is remembered for next time.
    choose(level, generation) {
        if (!this.active(generation) || this.screen !== 'chooser' || !this.session || !this.session.setLevel(level)) return;
        this.level = level;
        this.startRound();
    }
    // Level button: back to the chooser, abandoning (not scoring) the game.
    levels(generation) {
        if (!this.active(generation) || this.screen !== 'game') return;
        this.halt(); this.stopSpeech(); this.game = null; this.interrupted = false; this.screen = 'chooser';
        this.render();
    }
    startRound() {
        this.halt(); this.stopSpeech();
        this.game = this.session.newGame(); this.interrupted = false; this.screen = 'game';
        this.render();
        this.say(model.line(this.game.turn === model.JIBO ? 'jiboFirst' : 'youFirst', this.random, this.voice));
        if (this.game.turn === model.JIBO) this.scheduleReply();
    }
    play(cell, generation) {
        // Taps during Jibo's turn are ignored, never queued for later.
        if (!this.active(generation) || this.screen !== 'game' || this.interrupted || !this.game || this.timer !== null) return;
        const game = this.game;
        if (!game.play(cell)) return;
        this.click();
        if (game.over) { this.finishRound(game); return; }
        this.render();
        this.scheduleReply();
    }
    // Jibo's thinking beat: a short, varied pause (sometimes a "hmm") before
    // his move. Input stays live for New game, Level and Close throughout.
    scheduleReply() {
        const game = this.game, generation = this.generation;
        const beat = BEAT_MIN + Math.floor(Math.max(0, Math.min(0.999, Number(this.random()) || 0)) * (BEAT_MAX - BEAT_MIN));
        this.timer = timers.setTimeout(() => {
            if (generation !== this.generation || game !== this.game) return;
            this.timer = null;
            if (!this.active(generation)) {
                if (!this.leaving && global.be && global.be.currentSkill === this) {
                    this.interrupted = true; this.stopSpeech(); this.render();
                }
                return;
            }
            if (!game.reply()) { this.render(); return; }
            if (game.over) this.finishRound(game); else this.render();
        }, beat);
        this.render();
        if (!this.ownsSpeech() && this.random() < HMM_CHANCE) this.say(model.THINKING);
    }
    // A finished game is scored once, flips who opens the next one, and gets
    // exactly one reaction from Jibo.
    finishRound(game) {
        const result = this.session.record(game);
        this.render();
        if (result) this.say(model.reaction(result, game.level, this.random, this.voice), true);
        return result;
    }
    restart(generation) {
        if (!this.active(generation) || this.screen !== 'game') return;
        this.startRound();
    }
    halt() {
        if (this.timer !== null) timers.clearTimeout(this.timer);
        this.timer = null;
    }
    stop() {
        this.halt(); this.stopSpeech();
        this.events.forEach(remove => remove()); this.events = [];
    }
    // ---- Jibo's voice: optional and guarded --------------------------------
    // Uses Jibo's embodied speech service. Jibo speaks
    // only when the speech engine exposes which utterance is active, so a
    // stop can never reach anyone else's speech. A missing, busy or failing
    // speech service is skipped silently; play never waits for speech.
    speechApi() {
        try {
            const speech = jibo.embodied && jibo.embodied.speech;
            return speech && typeof speech.speak === 'function' && typeof speech.stop === 'function' ? speech : null;
        } catch (_) { return null; }
    }
    speechEngine() {
        try {
            const engine = jibo.embodied._embodied.speech, queue = engine && engine.unresolved;
            return engine && 'active' in engine && queue && typeof queue.has === 'function' && typeof queue.forEach === 'function' ? engine : null;
        } catch (_) { return null; }
    }
    // Ours: utterances still playing or queued, and ones already asked to
    // stop (the engine keeps a stopped utterance active until it unwinds).
    mine(session) { return !!session && (this.spoken.indexOf(session) >= 0 || this.stopping.indexOf(session) >= 0); }
    prune(engine) {
        const live = session => session === engine.active || engine.unresolved.has(session);
        this.spoken = this.spoken.filter(live); this.stopping = this.stopping.filter(live);
    }
    ownsSpeech() { const engine = this.speechEngine(); if (engine) this.prune(engine); return this.spoken.length > 0; }
    foreignQueued(engine) {
        let foreign = false;
        engine.unresolved.forEach(session => { if (!this.mine(session)) foreign = true; });
        return foreign;
    }
    speechBusy(engine) {
        try {
            const ours = this.mine(engine.active), tts = jibo.tts, listen = jibo.embodied.listen;
            if ((engine.active && !ours) || this.foreignQueued(engine)) return true;
            if (tts && (tts.isTalking || tts.isStopping) && !ours) return true;
            if (listen && typeof listen.getActiveMode === 'function' && listen.getActiveMode() !== null) return true;
            return !!(jibo.remote && jibo.remote._remoteConnection && jibo.remote._remoteConnection.isConnected);
        } catch (_) { return true; }
    }
    // replace: a result reaction may cut off Jibo's own earlier line.
    say(esml, replace) {
        if (!this.active(this.generation)) return false;
        const api = this.speechApi(), engine = this.speechEngine();
        if (!api || !engine || this.speechBusy(engine)) return false;
        if (this.ownsSpeech()) { if (!replace) return false; this.stopSpeech(); }
        try {
            const before = engine.active, queued = Array.from(engine.unresolved);
            const spoken = api.speak(esml, SPEAK_OPTIONS);
            // The engine starts or queues the new utterance synchronously.
            let session = engine.active !== before && !this.mine(engine.active) ? engine.active : null;
            if (!session) engine.unresolved.forEach(item => { if (queued.indexOf(item) < 0) session = item; });
            const settled = () => {
                [this.spoken, this.stopping].forEach(list => { const index = list.indexOf(session); if (index >= 0) list.splice(index, 1); });
            };
            if (session) this.spoken.push(session);
            Promise.resolve(spoken).then(settled, settled);
            return !!session;
        } catch (_) { return false; }
    }
    stopSpeech() {
        const api = this.speechApi(), engine = this.speechEngine();
        if (!api || !engine) return;
        try {
            this.prune(engine);
            if (!this.spoken.length) return;
            // stop() also clears the queue, so only when nothing foreign waits.
            if (this.foreignQueued(engine) || (engine.active && !this.mine(engine.active))) return;
            this.stopping = this.stopping.concat(this.spoken); this.spoken = [];
            Promise.resolve(api.stop()).catch(() => {});
        } catch (_) {}
    }
    // The native GUI click for a placed mark, when the sound is loaded.
    click() {
        try { if (jibo.sound && jibo.sound.exists('skill_button')) jibo.sound.play('skill_button'); } catch (_) {}
    }
    leave(generation) {
        if (!this.active(generation)) return;
        this.leaving = true; this.stop();
        this.exit({ noElementsOfSurprise: true });
    }
    close(done) {
        if (this.closing) {
            if (this.closing.finished) done(this.closing.error);
            else this.closing.callbacks.push(done);
            return;
        }
        this.generation++; this.opened = false; this.leaving = true; this.stop();
        const view = this.view, views = jibo.face && jibo.face.views;
        const closing = this.closing = { callbacks: [done], finished: false, error: null };
        let watching = null, timeout = null;
        const unwatch = () => {
            if (watching) { watching.off(attempt); watching = null; }
            if (timeout !== null) { timers.clearTimeout(timeout); timeout = null; }
        };
        const finish = error => {
            if (closing.finished) return;
            unwatch(); closing.finished = true; closing.error = error;
            // Keep the owned reference on an unverified cleanup for diagnosis.
            if (!error) { this.view = null; this.shapes = {}; this.game = null; this.session = null; }
            const callbacks = closing.callbacks; closing.callbacks = [];
            callbacks.forEach(callback => callback(error));
        };
        const attempt = () => {
            if (closing.finished) return;
            if (!view || view.state === 'destroyed') { finish(); return; }
            if (!views) { finish(new Error('game_view_lifecycle_unavailable')); return; }
            const process = views._viewProcess;
            if (process && (process.active || (process.processQueue && process.processQueue.length))) {
                if (watching) return;
                const event = views.events && views.events.process;
                if (!event || !event.on || !event.off) { finish(new Error('game_view_transition_unobservable')); return; }
                watching = event; watching.on(attempt);
                timeout = timers.setTimeout(() => finish(new Error('game_view_transition_timeout')), 2000);
                return;
            }
            unwatch();
            if (views.currentView === view) {
                timeout = timers.setTimeout(() => finish(new Error('game_view_close_timeout')), 2000);
                try {
                    views.changeView({ remove: true, leaveEmpty: views.viewStackLength === 1, transitionClose: views.TRANSITION.OUT }, () => {
                        if (views.currentView !== view && view.state === 'destroyed') finish();
                        else finish(new Error('game_view_close_incomplete'));
                    }, () => finish(new Error('game_view_close_failed')));
                } catch (error) { finish(error); }
                return;
            }
            try { lifecycle.disposeHiddenView(views, jibo.face.tween, view); finish(); }
            catch (error) { finish(error); }
        };
        attempt();
    }
    destroy(done) { this.close(error => super.destroy(baseError => done(error || baseError))); }
    statusText() {
        const game = this.game;
        if (this.interrupted) return 'New game to continue';
        if (game.over) return game.status();
        if (game.turn === model.JIBO) return game.last < 0 ? 'Jibo goes first…' : 'Jibo is thinking…';
        return game.last < 0 ? 'You go first · X' : 'Your turn · X';
    }
    render() {
        if (!this.view || this.view.state === 'destroyed' || !this.session || !this.shapes.cell0) return;
        const chooser = this.screen !== 'game' || !this.game, game = chooser ? null : this.game, p = this.palette || DEFAULT_PALETTE;
        this.screens.chooser.forEach(id => { this.controls[id].visible = chooser; });
        this.screens.game.forEach(id => { this.controls[id].visible = !chooser; });
        const box = (id, width, height, fill, border, thick) => this.shapes[id].clear().lineStyle(thick || 2, border, 1).beginFill(fill).drawRect(0, 0, width, height).endFill();
        // Every control is drawn on each render; the hidden screen is simply invisible.
        model.LEVELS.forEach(level => {
            const chosen = level === this.level;
            box('level-' + level, 400, 96, chosen ? p.surfaceSecondary : p.surface, chosen ? p.accent : p.border, chosen ? 6 : 2);
        });
        box('chooserClose', 200, 76, p.surface, p.border);
        const over = !!game && game.over, line = game ? game.result.line : [];
        for (let cell = 0; cell < 9; cell++) {
            const id = 'cell' + cell, mark = game ? game.board[cell] : '', won = line.indexOf(cell) >= 0, last = !!game && game.last === cell;
            // Winning line: bright fill and heavy border; the rest dim at the end.
            const fill = won ? p.win : over ? p.surfaceSecondary : p.surface;
            const border = won ? p.text : last ? p.accent : p.border;
            box(id, CELL_W, CELL_H, fill, border, won ? 7 : last ? 5 : 2);
            const glyph = this.glyphs && this.glyphs[id];
            if (glyph) {
                glyph.clear();
                const color = won ? p.surfaceSecondary : mark === 'X' ? p.x : p.o;
                glyph.alpha = over && !won ? 0.45 : 1;
                if (mark === 'X') drawX(glyph, CELL_W / 2, CELL_H / 2, 72, color);
                else if (mark === 'O') drawO(glyph, CELL_W / 2, CELL_H / 2, 74, color);
                // Winning line: a strike through each winning cell (rows,
                // columns, or stepped squares for diagonals).
                if (won) {
                    const step = line[1] - line[0], t = 10;
                    glyph.beginFill(p.background);
                    if (step === 1) glyph.drawRect(0, CELL_H / 2 - t / 2, CELL_W, t);
                    else if (step === 3) glyph.drawRect(CELL_W / 2 - t / 2, 0, t, CELL_H);
                    else for (let i = 0; i < 12; i++) {
                        const x = (CELL_W - t) * i / 11, y = (CELL_H - t) * i / 11;
                        glyph.drawRect(step === 4 ? x : CELL_W - t - x, y, t, t);
                    }
                    glyph.endFill();
                }
                // Last move: a short accent underline inside the cell.
                if (last && !won) glyph.beginFill(p.accent).drawRect(CELL_W / 2 - 24, CELL_H - 14, 48, 6).endFill();
            }
        }
        // New game is the primary action; all stay straight-edged for the archived renderer.
        box('newGame', 140, 80, over ? p.accent : p.surfaceSecondary, over ? p.text : p.accent, over ? 5 : 3);
        box('levelButton', 140, 80, p.surface, p.border);
        box('closeGame', 140, 80, p.surface, p.border);
        if (this.banner) {
            this.banner.clear();
            if (over) {
                const tone = game.result.winner === model.HUMAN ? p.accent : game.result.winner === model.JIBO ? p.o : p.border;
                this.banner.lineStyle(3, p.text, 1).beginFill(tone, 0.9).drawRect(-196, -26, 392, 52).endFill();
            }
        }
        this.banner.visible = !chooser;
        if (!game) return;
        const score = this.session.score;
        this.controls.gameStatus.text = this.statusText();
        this.controls.gameScore.text = 'You ' + score.you + ' · Jibo ' + score.jibo + ' · Draws ' + score.draws;
        this.controls.levelValue.text = LEVEL_NAMES[game.level];
    }
    decorate(view, generation) {
        const PIXI = global.PIXI;
        const chooser = this.screens.chooser = [], game = this.screens.game = [];
        this.controls = {}; this.shapes = {}; this.glyphs = {};
        const p = this.palette || DEFAULT_PALETTE, css = value => '#' + ('000000' + value.toString(16)).slice(-6);
        const add = object => view.stage.addChild(object);
        const background = new PIXI.Graphics();
        background.beginFill(p.background).drawRect(0, 0, 1280, 720).endFill();
        add(background);
        this.banner = add(new PIXI.Graphics());
        this.banner.position.set(640, 92);

        const label = (list, id, value, x, y, size, fill) => {
            const text = new PIXI.Text(value || ' ', {
                fontSize: size, fontFamily: 'Proxima Nova Soft', fill: fill || css(p.text), align: 'center'
            });
            text.anchor.set(0.5, 0.5);
            text.position.set(x, y);
            this.controls[id] = add(text);
            list.push(id);
        };
        const button = (list, id, x, y, width, height, callback) => {
            const control = new PIXI.Container();
            control.position.set(x, y);
            control.hitArea = new PIXI.Rectangle(0, 0, width, height);
            control.interactive = true;
            control.on('click', callback).on('tap', callback);
            this.shapes[id] = control.addChild(new PIXI.Graphics());
            if (/^cell\d$/.test(id)) this.glyphs[id] = control.addChild(new PIXI.Graphics());
            this.controls[id] = add(control);
            list.push(id);
        };
        label(chooser, 'chooserTitle', 'Tic-Tac-Toe', 640, 96, 48);
        label(chooser, 'chooserHint', 'Pick a level', 640, 152, 30, '#9CC9D6');
        model.LEVELS.forEach((level, index) => {
            const y = 192 + index * 112;
            button(chooser, 'level-' + level, 440, y, 400, 96, () => this.choose(level, generation));
            label(chooser, 'level-' + level + '-name', LEVEL_NAMES[level], 640, y + 36, 40);
            label(chooser, 'level-' + level + '-hint', LEVEL_HINTS[level], 640, y + 72, 24, '#9CC9D6');
        });
        button(chooser, 'chooserClose', 540, 540, 200, 76, () => { if (this.screen === 'chooser') this.leave(generation); });
        label(chooser, 'chooserCloseLabel', 'Close', 640, 578, 30);
        label(game, 'gameStatus', '', 640, 92, 36);
        label(game, 'gameScore', '', 640, 140, 26, '#9CC9D6');
        for (let cell = 0; cell < 9; cell++) {
            const x = BOARD_X + (cell % 3) * PITCH_X, y = BOARD_Y + Math.floor(cell / 3) * PITCH_Y;
            button(game, 'cell' + cell, x, y, CELL_W, CELL_H, () => this.play(cell, generation));
        }
        button(game, 'newGame', 418, 556, 140, 80, () => this.restart(generation));
        label(game, 'newGameLabel', 'New game', 488, 596, 25);
        button(game, 'levelButton', 570, 556, 140, 80, () => this.levels(generation));
        label(game, 'levelCaption', 'Level', 640, 578, 20, '#9CC9D6');
        label(game, 'levelValue', LEVEL_NAMES[this.level], 640, 610, 28);
        button(game, 'closeGame', 722, 556, 140, 80, () => { if (this.screen === 'game') this.leave(generation); });
        label(game, 'closeGameLabel', 'Close', 792, 596, 28);

    }
}
module.exports = TicTacToeSkill;
