--------------------------------------------
-- Modifiers
--------------------------------------------
local hyper = { "ctrl", "alt", "cmd" }
local ultra = { "shift", "ctrl", "alt", "cmd" }

local function hasHeldModifiers()
    local mods = hs.eventtap.checkKeyboardModifiers()
    return mods.cmd or mods.ctrl or mods.alt or mods.shift
end

--------------------------------------------
-- Reload config (manual + auto-reload on save)
--------------------------------------------
hs.hotkey.bind(hyper, "0", function() hs.reload() end)

local function reloadOnChange(files)
    for _, file in ipairs(files) do
        if file:sub(-4) == ".lua" then
            hs.reload()
            return
        end
    end
end
-- Watch the resolved real directory so editing symlinked ~/dotfiles/hammerspoon/init.lua reloads
local realInit = hs.fs.pathToAbsolute(hs.configdir .. "/init.lua")
local watchDir = realInit and realInit:match("(.*/)") or (hs.configdir .. "/")
-- Keep watcher global so Lua GC never collects it
configWatcher = hs.pathwatcher.new(watchDir, reloadOnChange):start()

hs.notify.new({ title = "Hammerspoon", informativeText = "Config loaded", withdrawAfter = 1 }):send()

--------------------------------------------
-- Window management (6x2 grid + undo)
--------------------------------------------
hs.grid.setGrid("6x2")
hs.grid.setMargins({ 0, 0 })
hs.window.animationDuration = 0

local lastFrames = {}

local function saveUndoFrame(win)
    local id = win:id()
    if id then
        lastFrames[id] = win:frame()
    end
end

local function withWin(fn)
    return function()
        local win = hs.window.focusedWindow()
        if not win then return end
        fn(win)
    end
end

local function setCell(x, y, w, h)
    return withWin(function(win)
        saveUndoFrame(win)
        hs.grid.set(win, { x = x, y = y, w = w, h = h }, win:screen())
    end)
end

-- Cycle horizontal widths while preserving current vertical row (full / top / bottom)
local function cycleHorizontal(positions)
    return withWin(function(win)
        saveUndoFrame(win)
        local screen = win:screen()
        local cur = hs.grid.get(win, screen)
        local nextPos = positions[1]
        for i, pos in ipairs(positions) do
            if cur.x == pos.x and cur.w == pos.w then
                nextPos = positions[(i % #positions) + 1]
                break
            end
        end
        local y = (cur.h == 1) and cur.y or 0
        local h = (cur.h == 1) and 1 or 2
        hs.grid.set(win, { x = nextPos.x, y = y, w = nextPos.w, h = h }, screen)
    end)
end

-- Snap to top or bottom half keeping current x & width (press again -> full height)
local function snapVertical(targetY)
    return withWin(function(win)
        saveUndoFrame(win)
        local screen = win:screen()
        local cur = hs.grid.get(win, screen)
        if cur.y == targetY and cur.h == 1 then
            hs.grid.set(win, { x = cur.x, y = 0, w = cur.w, h = 2 }, screen)
        else
            hs.grid.set(win, { x = cur.x, y = targetY, w = cur.w, h = 1 }, screen)
        end
    end)
end

-- Cycling halves / thirds / two-thirds
hs.hotkey.bind(hyper, "left",  cycleHorizontal({ { x = 0, w = 3 }, { x = 0, w = 4 }, { x = 0, w = 2 } }))
hs.hotkey.bind(hyper, "right", cycleHorizontal({ { x = 3, w = 3 }, { x = 2, w = 4 }, { x = 4, w = 2 } }))
hs.hotkey.bind(hyper, "space", cycleHorizontal({ { x = 2, w = 2 }, { x = 1, w = 4 } }))

-- Vertical top / bottom (preserves width) & maximize
hs.hotkey.bind(hyper, "up",     snapVertical(0))
hs.hotkey.bind(hyper, "down",   snapVertical(1))
hs.hotkey.bind(hyper, "return", withWin(function(win)
    saveUndoFrame(win)
    hs.grid.maximizeWindow(win)
end))

-- Undo last window snap (hyper + Backspace)
hs.hotkey.bind(hyper, "delete", withWin(function(win)
    local id = win:id()
    if id and lastFrames[id] then
        win:setFrame(lastFrames[id])
        lastFrames[id] = nil
    end
end))

-- Direct 2x2 quarters
hs.hotkey.bind(hyper, "u", setCell(0, 0, 3, 1)) -- top-left
hs.hotkey.bind(hyper, "i", setCell(3, 0, 3, 1)) -- top-right
hs.hotkey.bind(hyper, "j", setCell(0, 1, 3, 1)) -- bottom-left
hs.hotkey.bind(hyper, "k", setCell(3, 1, 3, 1)) -- bottom-right

-- Move window to next display and warp cursor to window center
hs.hotkey.bind(hyper, "tab", withWin(function(win)
    saveUndoFrame(win)
    win:moveToScreen(win:screen():next(), false, true)
    local f = win:frame()
    hs.mouse.absolutePosition({ x = f.x + f.w / 2, y = f.y + f.h / 2 })
end))

--------------------------------------------
-- Open or focus application
--------------------------------------------
local applicationHotkeys = {
    b = "Sublime Text",
    c = "Google Chrome",
    f = "Finder",
    g = "Ghostty",
    m = "Mimestream",
    o = "Obsidian",
    p = "1Password",
    s = "Safari",
    t = "T3 Code (Nightly)",
    v = "Visual Studio Code",
    z = "Zed",
}

for key, app in pairs(applicationHotkeys) do
    hs.hotkey.bind(hyper, key, function()
        hs.application.launchOrFocus(app)
    end)
end

--------------------------------------------
-- Press Cmd+Q twice to quit
--------------------------------------------
local quitModal = hs.hotkey.modal.new("cmd", "q")
local quitTimer = nil

function quitModal:entered()
    hs.alert.show("Press ⌘+Q again to quit", 1)
    if quitTimer then quitTimer:stop() end
    quitTimer = hs.timer.doAfter(1, function() quitModal:exit() end)
end

function quitModal:exited()
    if quitTimer then
        quitTimer:stop()
        quitTimer = nil
    end
end

quitModal:bind("cmd", "q", function()
    local app = hs.application.frontmostApplication()
    if app and not app:selectMenuItem("^Quit.*$", true) then
        app:kill()
    end
    quitModal:exit()
end)

quitModal:bind("", "escape", function() quitModal:exit() end)

--------------------------------------------
-- Defeat paste-blocking (type clipboard as keystrokes)
--------------------------------------------
local typePasteTimer = nil
hs.hotkey.bind(ultra, "v", function()
    local text = hs.pasteboard.getContents()
    if not text or #text == 0 then return end
    if typePasteTimer then
        typePasteTimer:stop()
        typePasteTimer = nil
    end
    -- Wait until all physical modifiers are released so held Shift/Ctrl/Opt/Cmd don't mangle keyStrokes
    local waited = 0
    typePasteTimer = hs.timer.doEvery(0.02, function()
        waited = waited + 1
        if not hasHeldModifiers() then
            typePasteTimer:stop()
            typePasteTimer = nil
            hs.eventtap.keyStrokes(text)
        elseif waited >= 75 then
            typePasteTimer:stop()
            typePasteTimer = nil
        end
    end)
end)

--------------------------------------------
-- Auto-mute built-in speakers when unplugging from external monitor
--------------------------------------------
local lastScreenCount = #hs.screen.allScreens()
screenWatcher = hs.screen.watcher.new(function()
    local count = #hs.screen.allScreens()
    if count < lastScreenCount then
        local out = hs.audiodevice.defaultOutputDevice()
        if out and out:name():lower():find("macbook") then
            out:setMuted(true)
        end
    end
    lastScreenCount = count
end):start()

--------------------------------------------
-- Search selected text with Google (default browser)
--------------------------------------------
local function urlEncode(str)
    return (str:gsub("([^%w%-_%.~])", function(c)
        return string.format("%%%02X", string.byte(c))
    end))
end

local function openGoogleSearch(rawText)
    if type(rawText) ~= "string" then return end
    local text = rawText:gsub("^%s+", ""):gsub("%s+$", ""):gsub("%s+", " ")
    if #text == 0 then return end

    if text:match("^https?://%S+$") then
        hs.urlevent.openURL(text)
    else
        hs.urlevent.openURL("https://www.google.com/search?q=" .. urlEncode(text))
    end
end

local function getSelectedTextViaAX()
    local ok, selected = pcall(function()
        local system = hs.axuielement.systemWideElement()
        if not system then return nil end
        local focused = system:attributeValue("AXFocusedUIElement")
        if not focused then return nil end
        return focused:attributeValue("AXSelectedText")
    end)
    if ok and type(selected) == "string" and selected:match("%S") then
        return selected
    end
    return nil
end

local searchPollTimer = nil

local function searchSelectedTextWithGoogle()
    local axText = getSelectedTextViaAX()
    if axText then
        openGoogleSearch(axText)
        return
    end

    -- Fallback for apps that don't expose AXSelectedText (e.g. Electron / Chrome without AX tree)
    if searchPollTimer then
        searchPollTimer:stop()
        searchPollTimer = nil
    end

    local savedClipboard = hs.pasteboard.readAllData()
    local beforeCount = hs.pasteboard.changeCount()

    local app = hs.application.frontmostApplication()
    local copiedViaMenu = app and app:selectMenuItem({ "Edit", "Copy" })

    local ticks = 0
    local fallbackSentAt = nil
    searchPollTimer = hs.timer.doEvery(0.03, function()
        ticks = ticks + 1
        if hs.pasteboard.changeCount() ~= beforeCount then
            searchPollTimer:stop()
            searchPollTimer = nil
            local copied = hs.pasteboard.getContents()
            if savedClipboard and next(savedClipboard) ~= nil then
                hs.pasteboard.writeAllData(savedClipboard)
            else
                hs.pasteboard.clearContents()
            end
            openGoogleSearch(copied)
            return
        end

        if not fallbackSentAt then
            -- Wait 5 ticks (150ms) for Edit->Copy when it succeeded; otherwise send Cmd+C once modifiers clear
            local readyForFallback = (not copiedViaMenu) or (ticks >= 5)
            if readyForFallback and not hasHeldModifiers() then
                fallbackSentAt = ticks
                hs.eventtap.keyStroke({ "cmd" }, "c", 20000)
                return
            end
            if ticks >= 50 then
                searchPollTimer:stop()
                searchPollTimer = nil
            end
            return
        end

        if ticks - fallbackSentAt >= 15 then
            searchPollTimer:stop()
            searchPollTimer = nil
        end
    end)
end

hs.hotkey.bind(ultra, "g", searchSelectedTextWithGoogle)
hs.urlevent.bind("search-google", searchSelectedTextWithGoogle)

--------------------------------------------
-- Volume keys (F1 = down, F2 = up, F3 = mute)
--------------------------------------------
local function sendMediaKey(key)
    hs.eventtap.event.newSystemKeyEvent(key, true):post()
    hs.eventtap.event.newSystemKeyEvent(key, false):post()
end

local function volDown() sendMediaKey("SOUND_DOWN") end
local function volUp()   sendMediaKey("SOUND_UP") end

hs.hotkey.bind({}, "f1", volDown, nil, volDown)
hs.hotkey.bind({}, "f2", volUp,   nil, volUp)
hs.hotkey.bind({}, "f3", function() sendMediaKey("MUTE") end)

--------------------------------------------
-- Lock screen + start screensaver
--------------------------------------------
hs.hotkey.bind(hyper, "l", function() hs.caffeinate.lockScreen() end)
hs.hotkey.bind(ultra, "l", function() hs.caffeinate.startScreensaver() end)
