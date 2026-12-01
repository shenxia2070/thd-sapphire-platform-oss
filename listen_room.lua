local function sapphireWaitingRoster(expected)
    local tags = Convars:GetStr("sv_tags")
    local match = type(tags) == "string" and tags:match("sapphire_(%x+)")
    if not match or #match ~= 16 then return nil end
    local data = LoadKeyValues("scripts/thd_platform/roster_" .. match .. ".txt")
    if type(data) ~= "table" then
        print("[SapphirePlatform] waiting roster was not found")
        return nil
    end

    local roster = {}
    for index = 1, expected do
        local entry = data[tostring(index)] or data[index]
        local account = entry and tonumber(entry.account)
        if not account or account < 1 or account > 4294967295 then
            print("[SapphirePlatform] waiting roster contains an invalid account")
            return nil
        end
        roster[index] = { account = account, name = tostring(entry.name or "玩家") }
    end
    print("[SapphirePlatform] waiting roster loaded: " .. #roster)
    return roster
end

local function sapphireSetup()
    local expected = tonumber(Convars:GetInt("sv_visiblemaxplayers")) or 0
    if expected < 1 or expected > 10 then
        print("[SapphirePlatform] invalid roster size: " .. expected)
        return
    end

    if GameRules.rank then
        local function localRank() end
        GameRules.rank.getScore = localRank
        GameRules.rank.initMatch = localRank
        GameRules.rank.syncMatch = localRank
    end
    if WebApi then
        function WebApi:BeforeMatch() end
        function WebApi:AfterMatch() end
    end

    GameRules:EnableCustomGameSetupAutoLaunch(false)
    GameRules:SetCustomGameSetupTimeout(-1)
    local allJoinedAt
    local roster = sapphireWaitingRoster(expected)
    local lastStates
    GameRules:GetGameModeEntity():SetContextThink("SapphirePlatformSetup", function()
        local state = GameRules:State_Get()
        if state < DOTA_GAMERULES_STATE_CUSTOM_GAME_SETUP then return 0.5 end
        if state ~= DOTA_GAMERULES_STATE_CUSTOM_GAME_SETUP then return nil end
        local seen = {}
        local connected = 0
        for id = 0, 63 do
            if PlayerResource:IsValidPlayerID(id) and not PlayerResource:IsFakeClient(id)
                and PlayerResource:GetConnectionState(id) == DOTA_CONNECTION_STATE_CONNECTED then
                local account = PlayerResource:GetSteamAccountID(id)
                if account ~= 0 and not seen[account] then
                    seen[account] = true
                    connected = connected + 1
                end
            end
        end
        if roster then
            local states, members = {}, {}
            connected = 0
            for index, member in ipairs(roster) do
                local ready = seen[member.account] and 1 or 0
                connected = connected + ready
                states[index] = tostring(ready)
                members[tostring(index)] = { name = member.name, connected = ready }
            end
            local stateKey = table.concat(states)
            if stateKey ~= lastStates then
                lastStates = stateKey
                CustomNetTables:SetTableValue("react_table", "sapphire_waiting", { members = members })
            end
        end
        if connected < expected then
            allJoinedAt = nil
            return 0.5
        end
        allJoinedAt = allJoinedAt or Time()
        if Time() - allJoinedAt < 10 then return 0.5 end

        print("[SapphirePlatform] roster present, starting setup")
        GameRules:FinishCustomGameSetup()
        return nil
    end, 0.5)
    print("[SapphirePlatform] waiting for " .. expected .. " player(s)")
end
