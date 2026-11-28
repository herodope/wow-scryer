local f = CreateFrame("Frame")
f:RegisterEvent("PLAYER_TARGET_CHANGED")
f:SetScript("OnEvent", function()
  local name = GetSpellInfo(133)
  local hp = UnitHealth("target")
  if hp > 1000 then
    print(name, hp)
  end
end)
