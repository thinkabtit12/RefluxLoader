RefluxLoader - Mod Manager
for Drunken Goddess Reflux
---------------------------------------------------------------------------------------------
A lightweight, reliable mod manager for Drunken Goddess Reflux. Designed to make installing mods painless, whether you're on Windows, Linux, a Steam Deck, or using a non-Steam copy.
Features


· One-Click UE4SS: Downloads and installs the latest UE4SS automatically.
· Linux / Steam Deck Support: Automatically applies the Wine/Proton dwmapi registry fix so UE4SS actually loads. No more editing user.reg by hand.
· Anti-Crash Logic: Automatically disables the default UE4SS mods that are known to crash this specific game.
· Safe and Clean: Deploys mods with numbered prefixes for load order, and only removes files it installed. Your manual mods are left untouched.
· Cross-Platform: Works natively on Windows and Linux.


How to Use
1. Launch RefluxLoader.
2. Click Install UE4SS (if you don't have it).
3. (Linux only) Point it to your Wine prefix in Settings and click Apply Wine fix.
4. Drag and drop your mod .zip files into the window.
5. Click Deploy.
6. Launch the game and enjoy.
Load Order: Mods lower in the list are loaded later and will overwrite conflicts. Use the Up/Down arrows to sort them.
----------------------------------------------------------------------


Known Issues and Troubleshooting
1. Mods aren't loading on Linux / Steam Deck (Lutris)
· Issue: You click "Apply Wine fix" in RefluxLoader, it is successful, but UE4SS still doesn't load.
· Cause: Lutris sometimes ignores the Wine registry edits made by external tools.
· Fix: You need to force the DLL override in Lutris directly.
  1. Open Lutris, right-click the game, and select Configure.
  2. Go to the System options tab.
  3. Scroll down to Environment variables and add a new one:
     · Key: WINEDLLOVERRIDES
     · Value: Value: dwmapi=n,b;version=n,b
  4. Save and launch the game.
2. The game crashes immediately after installing UE4SS
· Issue: The game launches to a black screen and crashes.
· Cause: The default mods included with UE4SS (ConsoleEnablerMod, CheatManagerEnablerMod) are known to crash Drunken Goddess Reflux.
· Fix: RefluxLoader has anti-crash logic built-in to set these to 0 in mods.txt. If you are still crashing, open Win64/ue4ss/Mods/mods.txt manually and ensure those lines end in : 0.
3. "Launch failed: [Errno 2] No such file or directory" on Linux
· Issue: You click "Deploy & Launch" and get an error saying the file doesn't exist, and the path cuts off at a space.
· Cause: Linux commands break if a folder has spaces in its name (e.g., "Drunken Goddess Reflux") and the path isn't in quotes.
· Fix: Go to Settings and look at your Launch Command. If you are pointing directly to an .exe or a script, wrap the path in quotes. Alternatively, if you use Lutris, use the protocol instead: xdg-open lutris:rungame/your-game-identifier
4. Videos are green / Cutscenes are broken on Linux
· Issue: The game plays, but all video files show up as a solid green screen.
· Cause: Wine's built-in media decoder sometimes struggles with the game's video codec.
· Fix: Try changing the Wine runner in Lutris to Proton-GE or Proton Experimental.
5. "Mods/X already exists and isn't managed by RefluxLoader" warning
· Issue: You get a yellow warning when deploying.
· Cause: You previously installed a mod manually (or via an older tool), and RefluxLoader refuses to overwrite files it didn't create to protect your data.
· Fix: Navigate to your Win64/ue4ss/Mods/ folder and manually delete the old mod folder, then click Deploy again.
