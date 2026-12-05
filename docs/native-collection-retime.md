# Preserve native Collection playback duration when appending

GameToBlend exports native Unity animations into NLA at 30 FPS, with frame 1 as zero seconds.
The Collection records its source rate, currently adapted rate, and timeline origin; each
authored Action also records its source duration in seconds. Opening the original .blend or
appending into a 30 FPS scene does not require an adjustment.

Blender's ordinary Append / Asset Browser import preserves NLA **frames**, not seconds. An
asset that lasts one second at 30 FPS lasts 1.25 seconds at 24 FPS before adaptation. There is
no automatic retime or executable code embedded in the asset.

1. From this repository, install `gametoblend/blender_retime.py` as a local Blender add-on
   using Preferences > Add-ons > Install from Disk. Enable **GameToBlend Native Collection Timing**.
2. Append the asset as a local editable Collection, not Link, Append (Reuse Data), or an
   instance. Set the target scene rate before adapting.
3. Select an object in that Collection. Press F3 and run **Adapt GameToBlend Collection to Scene FPS**.
   This does not change scene FPS or frame range. It leaves Action keys, current mute and
   repeat settings, and supported property-only drivers intact. The native clips remain
   separate NLA tracks; unmute the one you want to play.
4. You can run it again if the scene FPS changes. Re-running at the same rate is a no-op.

This is for unedited native GameToBlend NLA Collections with timing metadata. Re-export
older assets. For linked/reused data, an instance or custom active Action, use an
independent clean Append; for FBX previews or wider edits, retime manually.
