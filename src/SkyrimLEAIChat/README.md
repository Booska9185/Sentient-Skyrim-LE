# Sentient Skyrim LE NPC scene fix

This build adds a load-safe, furniture-aware conversation director for Skyrim LE.

## What changed

- Conversation scanning waits until the loaded save has settled and the player/world is ready. This prevents the first scan from running during the load race.
- Nearby NPCs can start a scene in place when they are already close enough; they do not need to be forced into a separate gathering point.
- When a group does need to gather, an anchor can remain seated at furniture while the other NPCs walk to it.
- Sleeping actors are excluded. Awake actors using furniture keep their package and position instead of being restrained by the director.
- Scene progress is visible through throttled HUD indicators and the Sentient log: world ready, scanning, gathering, walking, arrival, group changes, and scene start.
- Same-place matching covers the current interior or exterior worldspace, with a larger nearby radius for natural conversations.
- Local-map terrain detail now bakes from 1024px texture samples with a tighter landscape repeat, so the 3D ground keeps visible Skyrim texture grain instead of looking like a stretched low-resolution placeholder.
- Ground-detail requests now retry after a brief backoff when the map opens before the LAND index is ready, preventing a transient 404 from leaving the map permanently on its coarse vertex-color fallback.
- The WebGL terrain test no longer assumes ground elevation is positive; low-elevation cells such as Whiterun now receive their real LAND texture instead of the gray/brown height-tint fallback.
- NPC gathering now uses Skyrim's `KeepOffsetFromActor` navmesh pathing for actors outside the conversation bubble, so they visibly walk toward the anchor before the scene starts; `ClearKeepOffsetFromActor` releases them back to their normal package on arrival or abort. If a mod package or broken navmesh refuses the walk, the director starts the conversation after a short grace period instead of suppressing it forever.
- Multi-NPC scenes use a bounded soft behavior override: actors keep normal patrol, work, drink, lean, sit, and other idle packages inside an anchor-centered conversation bubble. A seated/furniture actor remains where the game put them; actors who drift toward the outer edge receive a throttled `StartConversation` walk-back request. If a package still tries to carry an actor away, a short edge leash pulse keeps them from leaving, then releases and retries pathing. Temporary pathing look-at targets provide body language, and `ClearLookAt` plus `EvaluatePackage` restores normal AI when the scene ends. Combat, distance, and lost sight do not cancel the scene; only scene completion or a cell change releases it.
- Automatic scenes, ambient barks, vanilla subtitle capture, and AI nearby-entity payloads are restricted to the player's current interior cell or exterior worldspace, preventing an outside guard from speaking into an interior scene.
- Vanilla and ambient subtitle lines are copied into the active listen session and nearby NPC memories, so guards and witnesses can react to what was just said. Guard participants receive a duty-first prompt that preserves warnings and lawful escalation when the scene indicates trespassing or disorder; a `[CRIME:amount]` response also attempts to add Skyrim's current-hold bounty while recording the report in the local chronicle.

## Skyrim LE map fix

The map builder now uses Skyrim LE's canonical master order when `plugins.txt` is unavailable. Previously, the fallback sorted masters by file time, producing world IDs such as `0400003C` while the live pose used `0000003C`; that mismatch made both the 2D overview and 3D/local map appear empty. The corrected fallback resolves Skyrim to world `0000003C`, so local map data loads normally.

## Build and install

Run `build.bat` from this directory to compile `SkyrimLEAIChat.dll`, then run `install_plugin.ps1` after Skyrim and SKSE are closed. The installed plugin is loaded from `Data\\SKSE\\Plugins\\SkyrimLEAIChat.dll`.

Verification performed for this fix: the DLL compiled successfully, and the map backend reports `ready` with world `0000003C` plus local exterior data (1,366 objects and 25 land cells) from the installed Skyrim data folder.
