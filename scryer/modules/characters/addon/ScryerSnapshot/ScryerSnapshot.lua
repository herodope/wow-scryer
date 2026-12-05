-- ScryerSnapshot: a snapshot of this character for Scryer's characters module.
--
-- It saves only when you type /snapshot. It registers no events, hooks and
-- timers, so it does nothing until the command runs.
--
-- What a snapshot holds, as the game gives it (Scryer interprets it):
--   identity      GUID, first name and surname, realm, class and race file
--                 names, faction, level, client build
--   equipped      inventory slots 1-19, each the item string from its link
--   bags          keyring, backpack, bags 1-4 and the reagent bag
--   bank          character bank tabs 1-9, only when a banker window is open;
--                 otherwise the last bank snapshot is kept
--   talents       rank per TraitDefinition ID of the active talent config
--   professions   skill line, name, level and max level
--   money         copper
-- Each part keeps its own time, so a bank seen days ago stays marked as such.
--
-- ScryerSnapshotDB = { v = 1, chars = { [guid] = <snapshot> } }
-- WoW writes it to WTF/Account/<account>/SavedVariables/ScryerSnapshot.lua on
-- /reload or logout.

local SCHEMA = 1
local VERSION = "0.1.0"

local EQUIPPED_FIRST, EQUIPPED_LAST = 1, 19

local function BagIDs(names)
    local ids = {}
    for _, name in ipairs(names) do
        local id = Enum.BagIndex[name]
        if id then ids[#ids + 1] = id end
    end
    return ids
end

local BAGS = BagIDs({ "Keyring", "Backpack", "Bag_1", "Bag_2", "Bag_3", "Bag_4", "ReagentBag" })
local BANK = BagIDs({ "CharacterBankTab_1", "CharacterBankTab_2", "CharacterBankTab_3",
    "CharacterBankTab_4", "CharacterBankTab_5", "CharacterBankTab_6", "CharacterBankTab_7",
    "CharacterBankTab_8", "CharacterBankTab_9" })

local function Print(msg)
    print("|cff66ccffScryerSnapshot|r: " .. msg)
end

local function DB()
    local db = ScryerSnapshotDB
    if type(db) ~= "table" then
        db = {}
        ScryerSnapshotDB = db
    end
    db.v = SCHEMA
    if type(db.chars) ~= "table" then db.chars = {} end
    return db
end

-- The "item:..." part of a link (or the whole link for anything else). Forever
-- colors links as "|cnIQ4:|Hitem:...|h", so the string is taken from |H to |h.
local function LinkString(link)
    return link:match("|H(.-)|h") or link
end

local function ReadEquipped()
    local items, n = {}, 0
    for slot = EQUIPPED_FIRST, EQUIPPED_LAST do
        local link = GetInventoryItemLink("player", slot)
        if link then
            items[slot] = LinkString(link)
            n = n + 1
        end
    end
    return items, n
end

-- One container: { bag, size, items = { [slot] = item string }, counts = { [slot] = n } }
-- (counts only above 1); nil when the game says it has no slots.
local function ReadContainer(bagID)
    local size = C_Container.GetContainerNumSlots(bagID) or 0
    if size <= 0 then return nil, 0 end
    local items, counts, n = {}, {}, 0
    for slot = 1, size do
        local info = C_Container.GetContainerItemInfo(bagID, slot)
        local link = info and (info.hyperlink or C_Container.GetContainerItemLink(bagID, slot))
        if link then
            items[slot] = LinkString(link)
            if (info.stackCount or 1) > 1 then counts[slot] = info.stackCount end
            n = n + 1
        end
    end
    return { bag = bagID, size = size, items = items, counts = counts }, n
end

local function ReadContainers(ids)
    local list, total = {}, 0
    for _, id in ipairs(ids) do
        local c, n = ReadContainer(id)
        if c then
            list[#list + 1] = c
            total = total + n
        end
    end
    return list, total
end

local function AtBank()
    local PIT = Enum.PlayerInteractionType
    local IsInteracting = C_PlayerInteractionManager and C_PlayerInteractionManager.IsInteractingWithNpcOfType
    if not IsInteracting then return false end
    -- Some bankers open the character bank as CharacterBanker rather than Banker.
    return (PIT.Banker and IsInteracting(PIT.Banker)) or (PIT.CharacterBanker and IsInteracting(PIT.CharacterBanker)) or false
end

-- TraitDefinition ID -> rank for the active talent config; nil when it cannot be read.
local function ReadTalentRanks()
    if not (C_ClassTalents and C_Traits) then return nil end
    local configID = C_ClassTalents.GetActiveConfigID()
    if not configID then return nil end
    local config = C_Traits.GetConfigInfo(configID)
    if not config or not config.treeIDs then return nil end
    local ranks = {}
    for _, treeID in ipairs(config.treeIDs) do
        for _, nodeID in ipairs(C_Traits.GetTreeNodes(treeID)) do
            local node = C_Traits.GetNodeInfo(configID, nodeID)
            -- currentRank also counts ranks granted without spending points.
            local rank = node and (node.currentRank or node.ranksPurchased) or 0
            if rank > 0 and node.activeEntry then
                local entry = C_Traits.GetEntryInfo(configID, node.activeEntry.entryID)
                if entry and entry.definitionID then ranks[entry.definitionID] = rank end
            end
        end
    end
    return ranks
end

local function ReadProfessions()
    local list = {}
    local function Add(index)
        if not index then return end
        local name, _, level, maxLevel, _, _, skillLine = GetProfessionInfo(index)
        if skillLine then
            list[#list + 1] = { skillLine = skillLine, name = name, level = level, max = maxLevel }
        end
    end
    local a, b, c, d, e, f = GetProfessions()
    Add(a); Add(b); Add(c); Add(d); Add(e); Add(f)
    return list
end

local function ReadIdentity(snap, guid)
    -- Forever: UnitFullName gives the first name and the surname, not a realm.
    local first, surname = UnitFullName("player")
    local _, classFile = UnitClass("player")
    local raceName, raceFile, raceID = UnitRace("player")
    local version, build = GetBuildInfo()
    snap.guid = guid
    snap.first, snap.surname = first, surname
    snap.realm = (GetNormalizedRealmName and GetNormalizedRealmName()) or GetRealmName() or ""
    snap.class = classFile
    snap.race, snap.raceName, snap.raceID = raceFile, raceName, raceID
    snap.faction = UnitFactionGroup("player")
    snap.level = UnitLevel("player")
    snap.build = version .. "." .. build
    snap.addon = VERSION
end

local function Ago(t)
    return t and date("%Y-%m-%d %H:%M", t) or "never"
end

local function Snapshot()
    local guid = UnitGUID("player")
    if not guid then
        Print("your character cannot be read yet; try again in a moment.")
        return
    end
    local db = DB()
    local snap = db.chars[guid]
    if type(snap) ~= "table" then
        snap = {}
        db.chars[guid] = snap
    end
    local now = time()
    ReadIdentity(snap, guid)
    snap.time = now

    local equipped, nEquipped = ReadEquipped()
    snap.equipped = { time = now, items = equipped }
    local bags, nBags = ReadContainers(BAGS)
    snap.bags = { time = now, containers = bags }
    snap.money = { time = now, copper = GetMoney() }
    snap.professions = { time = now, list = ReadProfessions() }

    local ranks = ReadTalentRanks()
    local talentNote = ""
    if ranks then
        snap.talents = { time = now, ranks = ranks }
    else
        talentNote = " Talents could not be read (kept from " .. Ago(snap.talents and snap.talents.time) .. ")."
    end

    local bankNote
    if AtBank() then
        local bank, nBank = ReadContainers(BANK)
        snap.bank = { time = now, containers = bank }
        bankNote = nBank .. " bank items"
    elseif snap.bank then
        bankNote = "bank kept from " .. Ago(snap.bank.time) .. " (open your bank to update it)"
    else
        bankNote = "no bank yet (open your bank and type /snapshot again)"
    end

    Print(("saved: %d equipped, %d bag items, %s.%s Scryer reads it after /reload or logout.")
        :format(nEquipped, nBags, bankNote, talentNote))
end

local function Status()
    local guid = UnitGUID("player")
    local db = DB()
    local snap = guid and db.chars[guid]
    local count = 0
    for _ in pairs(db.chars) do count = count + 1 end
    if type(snap) ~= "table" then
        Print(("no snapshot of this character yet (%d of other characters). Type /snapshot."):format(count))
        return
    end
    Print(("this character: gear %s, bags %s, bank %s, talents %s. %d characters saved."):format(
        Ago(snap.equipped and snap.equipped.time), Ago(snap.bags and snap.bags.time),
        Ago(snap.bank and snap.bank.time), Ago(snap.talents and snap.talents.time), count))
end

local forgotten  -- { guid, snapshot } of the last /snapshot forget, for /snapshot undo

local function Forget()
    local guid = UnitGUID("player")
    local db = DB()
    if not guid or type(db.chars[guid]) ~= "table" then
        Print("no snapshot of this character to remove.")
        return
    end
    forgotten = { guid, db.chars[guid] }
    db.chars[guid] = nil
    Print("removed this character's snapshot. /snapshot undo puts it back (until you log out).")
end

local function Undo()
    if not forgotten then
        Print("nothing to undo.")
        return
    end
    DB().chars[forgotten[1]] = forgotten[2]
    forgotten = nil
    Print("snapshot restored.")
end

local function Help()
    Print("/snapshot saves this character (at the bank: the bank too). "
        .. "/snapshot status, /snapshot forget, /snapshot undo.")
end

local COMMANDS = { [""] = Snapshot, status = Status, forget = Forget, undo = Undo, help = Help }

-- luacheck: globals SLASH_SCRYERSNAPSHOT1 SLASH_SCRYERSNAPSHOT2
SLASH_SCRYERSNAPSHOT1 = "/snapshot"
SLASH_SCRYERSNAPSHOT2 = "/scryersnapshot"
SlashCmdList.SCRYERSNAPSHOT = function(msg)
    local cmd = (msg or ""):lower():match("^%s*(%S*)")
    local fn = COMMANDS[cmd]
    if fn then fn() else Help() end
end
