"""
Bukkit/Paper Plugin Development Reference
==========================================
Injected as a tool for the LLM coder so it can write plugins
without needing a hardcoded reference implementation.

This is distilled knowledge of what works and what doesn't,
learned from many failed runs against real Paper servers.
"""


BUILD_CONTRACT = """\
BUILD CONTRACT — How auto-build works:
  1. Put Java source in: /tmp/<PluginName>/src/<package/path>/<Class>.java
  2. Put plugin.yml in:  /tmp/<PluginName>/resources/plugin.yml
  3. Print JAVA_SOURCE: <first 2000 chars of your source>
  4. DONE — auto-build finds classpath, compiles, packages the JAR.

  DO NOT run javac, jar, or find classpath JARs yourself.
  DO NOT use open() or os.path — files live IN the Docker container.
  Use: subprocess.run(['docker','exec','-i',CID,'sh','-c',
       'cat > /path/to/file'], input=content, text=True, check=True)

Example plugin.yml:
  name: MyPlugin
  version: "1.0"
  main: com.myplugin.MyPlugin
  api-version: "1.20"
  commands:          # only if plugin registers commands
    mycommand:
      description: Does something
      usage: /mycommand [args]
"""


ARCHITECTURE_PATTERNS = """\
ARCHITECTURE PATTERNS — Choose the right one:

PATTERN A: SCHEDULED REPEATING TASK
  When: continuous world scanning (gravity, crop growth, area effects)
  Why: runs every N ticks regardless of player actions or events

    Bukkit.getScheduler().runTaskTimer(this, () -> {
        try {
            // your scanning/processing logic
        } catch (Exception e) {
            getLogger().severe("Error: " + e.getMessage());
        }
    }, 20L, 2L);  // 20-tick delay, runs every 2 ticks

  RULES:
  - ALWAYS try-catch the lambda — uncaught exceptions silently kill the task
  - ALWAYS cancel in onDisable(): Bukkit.getScheduler().cancelTasks(this);
  - 20 ticks = 1 second. Use 20L startup delay, 2L-5L period.
  - Limit work per tick (max 200 blocks) to prevent lag.

PATTERN B: EVENT LISTENER
  When: reacting to player actions, entity events, world events

    public class MyPlugin extends JavaPlugin implements Listener {
        @Override public void onEnable() {
            getServer().getPluginManager().registerEvents(this, this);
        }
        @EventHandler
        public void onPlayerDeath(PlayerDeathEvent event) {
            event.setKeepInventory(true);
            event.getDrops().clear();
        }
    }

  RULES:
  - BlockPlaceEvent does NOT fire for RCON 'setblock' — only real players
  - BlockBreakEvent does NOT fire for RCON 'fill air'
  - CreatureSpawnEvent: check getSpawnReason() to distinguish natural vs command

PATTERN C: GAMERULE MANIPULATION
  When: toggling built-in server behaviors (keepInventory, doDaylightCycle)

    world.setGameRule(GameRule.KEEP_INVENTORY, true);
    // or set time directly:
    world.setTime(6000L);  // noon

  Simplest approach — often a 5-line plugin. Good for:
  keepInventory, doDaylightCycle, doMobSpawning, doWeatherCycle

PATTERN D: CUSTOM COMMAND
  When: adding /home, /heal, /fly, /spawn, etc.

    // plugin.yml must declare the command
    // In onEnable: getCommand("heal").setExecutor(this);
    // Implement CommandExecutor interface
    // RCON can test: rcon('heal playerName')
"""


WORLD_SCANNING_GUIDE = """\
SAFE WORLD SCANNING (avoiding world-eating):

DANGER: Scanning all Y levels in all chunks converts millions of
stone-above-air cave ceiling blocks. This WILL destroy the world.

SAFE: Use heightmap — scan from surface down 20 blocks per column:

    for (Chunk chunk : world.getLoadedChunks()) {
        int cx = chunk.getX() * 16;
        int cz = chunk.getZ() * 16;
        for (int x = 0; x < 16; x++) {
            for (int z = 0; z < 16; z++) {
                if (count >= 200) return;  // per-tick budget
                int topY = world.getHighestBlockYAt(cx + x, cz + z);
                int bottomY = Math.max(topY - 20, world.getMinHeight() + 1);
                for (int y = topY; y >= bottomY; y--) {
                    Block b = world.getBlockAt(cx + x, y, cz + z);
                    // process block...
                    break;  // one block per column per tick for cascading
                }
            }
        }
    }

This catches surface blocks at ANY height (y=70 terrain OR y=200 builds)
while skipping deep cave ceilings entirely.
"""


API_QUICK_REFERENCE = """\
BUKKIT API QUICK REFERENCE:

MATERIALS: Material.STONE, COBBLESTONE, DIRT, GRASS_BLOCK, SAND, GRAVEL,
  OAK_LOG, DIAMOND_ORE, AIR, WATER, LAVA, BEDROCK, etc.

BLOCKS:
  Block b = world.getBlockAt(x, y, z);
  b.getType() → Material
  b.setType(Material.AIR)
  b.getRelative(0, -1, 0) → Block below
  b.getBlockData() → BlockData

WORLD:
  World world = Bukkit.getWorlds().get(0);
  world.getLoadedChunks() → Chunk[]
  world.getHighestBlockYAt(x, z) → int (surface height)
  world.spawnFallingBlock(loc.add(0.5,0,0.5), blockData) → FallingBlock
  world.setTime(6000L)       // 0=dawn, 6000=noon, 18000=midnight
  world.getTime() → long
  world.setStorm(false)
  world.setGameRule(GameRule.KEEP_INVENTORY, true)

PLAYER:
  Player p = Bukkit.getPlayer("name");
  p.teleport(location)
  p.setHealth(20.0)
  p.setFoodLevel(20)
  p.getInventory()
  p.setGameMode(GameMode.SURVIVAL)
  p.setAllowFlight(true) / p.setFlying(true)

SCHEDULER:
  Bukkit.getScheduler().runTaskTimer(plugin, runnable, delayTicks, periodTicks)
  Bukkit.getScheduler().runTaskLater(plugin, runnable, delayTicks)
  Bukkit.getScheduler().cancelTasks(plugin)

COMMON EVENTS:
  PlayerJoinEvent       → .getPlayer(), .setJoinMessage("...")
  PlayerDeathEvent      → .setKeepInventory(true), .getDrops().clear()
  PlayerRespawnEvent    → .setRespawnLocation(loc)
  BlockPlaceEvent       → .getBlock(), .getPlayer()  ⚠ NOT for RCON setblock
  BlockBreakEvent       → .getBlock(), .getPlayer()  ⚠ NOT for RCON fill
  CreatureSpawnEvent    → .getEntityType(), .getSpawnReason(), .setCancelled(true)
  EntityDeathEvent      → .getEntity(), .getDrops()
  FoodLevelChangeEvent  → .setFoodLevel(20) prevents hunger
  WeatherChangeEvent    → .setCancelled(true) prevents rain/storms
"""


RCON_TESTING = """\
RCON TESTING PATTERNS (Paper Server):

PAPER RCON QUIRKS:
  - 'execute if block X Y Z minecraft:air' → "Test passed" or ""
  - 'execute if ... run say MSG' → ALWAYS returns "" (say goes to console only)
    ⚠ NEVER use 'run say' for verification — use bare 'execute if'
  - 'time query daytime' → "The time is: NNNN"
  - 'gamerule keepInventory' → "true" or "false"
  - 'kill @e[type=zombie]' → "Killed N entities"
  - 'data get entity @p' → player NBT (inventory, health, etc.)

TEST: Block was removed/fell
  rcon('forceload add X Z')
  time.sleep(2)
  rcon('fill X 60 Z X 200 Z minecraft:air')  # clear column
  time.sleep(1)
  rcon('setblock X 70 Z minecraft:stone')      # place at ground level
  time.sleep(15)
  result = rcon('execute if block X 70 Z minecraft:air')
  passed = result.strip() and 'fail' not in result.lower()

TEST: Time staying at value
  rcon('time set 0')
  time.sleep(30)
  result = rcon('time query daytime')
  # parse number, check it's near expected value

TEST: Gamerule was set
  result = rcon('gamerule keepInventory')
  passed = 'true' in result.lower()

TEST: No mobs spawning
  rcon('kill @e[type=!player]')
  time.sleep(60)
  result = rcon('execute if entity @e[type=zombie]')
  passed = not result.strip()  # empty = no zombies = test passed

TEST: Command works
  result = rcon('mycommand arg1')
  passed = 'expected output' in result
"""


PITFALLS = """\
KNOWN PITFALLS:
  1. BlockPlaceEvent doesn't fire for RCON setblock — use scheduled task
  2. Timer exceptions are SILENT — always try-catch the lambda body
  3. Paper RCON 'run say' returns empty — use bare 'execute if'
  4. Scanning all Y levels eats the world — use getHighestBlockYAt
  5. 1-tick timer (1L) is too fast — use 2L-5L period
  6. No onDisable = timer leak on reload — always cancelTasks(this)
  7. getForceLoadedChunks() may not exist — use getLoadedChunks()
  8. Java in Python f-strings needs doubled braces {{ }}
  9. plugin.yml main: must match actual package.ClassName
  10. Always include api-version: "1.20" in plugin.yml
"""


def get_full_reference() -> str:
    """Complete reference for plugin BUILD steps."""
    return "\n\n".join([
        "=" * 60,
        "BUKKIT PLUGIN DEVELOPMENT REFERENCE",
        "=" * 60,
        BUILD_CONTRACT,
        ARCHITECTURE_PATTERNS,
        WORLD_SCANNING_GUIDE,
        API_QUICK_REFERENCE,
        PITFALLS,
    ])


def get_testing_reference() -> str:
    """Reference for plugin TEST/VERIFY steps."""
    return RCON_TESTING


def get_build_contract() -> str:
    """Just the build contract for recovery paths."""
    return BUILD_CONTRACT
