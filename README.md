# Pygame + Redis Multiplayer Mini Game

A small distributed multiplayer arena game built with Pygame.

Each player runs the game client locally, and all clients sync through Redis Pub/Sub.

## Features

- Real-time player position sync through Redis
- Low-latency message broadcast (state + shots)
- Multiple players can join using unique player IDs
- Simple shooting + hit detection + scoreboard

## Requirements

- Python 3.10+
- Redis server running (local or remote)

## Setup

1. Install dependencies:

   [pip install -r requirements.txt]

2. Start Redis (either locally or via Docker):

   Start local Redis server:
   ```bash
   redis-server
   ```

   Or, use Docker to run Redis:
   ```bash
   docker pull redis:latest
   docker run --name redis-game -p 6379:6379 -d redis:latest
   ```

3. Run the game client (open one terminal per player):

   python game.py --player-id player1
   python game.py --player-id player2

## Optional Arguments

- --host : Redis host (default: localhost)
- --port : Redis port (default: 6379)
- --channel : Pub/Sub channel (default: mp_arena)
- --player-id : Unique player name for this client

Example:

python game.py --player-id p3 --host 127.0.0.1 --port 6379 --channel my_room

## Controls

- Move: WASD or Arrow Keys
- Shoot: Space
- Quit: Esc or window close

## Notes

- The same machine can run multiple players by opening multiple terminals.
- For LAN/Internet play, point all clients to the same reachable Redis instance.
