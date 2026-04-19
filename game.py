import argparse
import json
import math
import os
import queue
import random
import re
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Dict, List, Tuple, Optional

import pygame
import redis


WIDTH = 960
HEIGHT = 600
FPS = 60
PLAYER_SIZE = 32
PLAYER_SPRITES = ["assets/Ship_1.png", "assets/Ship_2.png", "assets/Ship_3.png", "assets/Ship_4.png", "assets/Ship_5.png"]
PLAYER_SPEED = 260.0
BULLET_SPEED = 460.0
BULLET_RADIUS = 4
PLAYER_RADIUS = PLAYER_SIZE // 2
SPRITE_BASE_ANGLE_OFFSET = 90.0
PLAYER_MAX_HP = 10
SHOT_COOLDOWN = 0.5
NETWORK_TICK = 1.0 / 30.0
STATE_TIMEOUT = 3.0

BACKGROUND = (20, 26, 34)
GRID = (37, 48, 61)
TEXT = (230, 238, 248)
SELF_COLOR = (255, 203, 107)
BULLET_COLOR = (255, 183, 0)


@dataclass
class RemotePlayer:
    x: float
    y: float
    hp: int
    score: int
    color: Tuple[int, int, int]
    sprite_id: Optional[str]
    angle: float
    last_seen: float


@dataclass
class Bullet:
    owner: str
    x: float
    y: float
    dx: float
    dy: float


class RedisReceiver(threading.Thread):
    def __init__(self, client: redis.Redis, channel: str, inbox: queue.Queue):
        super().__init__(daemon=True)
        self.client = client
        self.channel = channel
        self.inbox = inbox
        self.pubsub = self.client.pubsub(ignore_subscribe_messages=True)
        self.running = True

    def run(self) -> None:
        self.pubsub.subscribe(self.channel)
        while self.running:
            message = self.pubsub.get_message(timeout=1.0)
            if not message:
                continue
            data = message.get("data")
            if not isinstance(data, (bytes, bytearray)):
                continue
            try:
                payload = json.loads(data.decode("utf-8"))
                self.inbox.put(payload)
            except Exception:
                # Ignore malformed network packets.
                pass

    def stop(self) -> None:
        self.running = False
        try:
            self.pubsub.close()
        except Exception:
            pass


class Game:
    def __init__(
        self,
        redis_host: str,
        redis_port: int,
        channel: str,
        player_id: str,
    ):
        pygame.init()
        pygame.display.set_caption("Redis Multiplayer Arena")
        self.screen = pygame.display.set_mode((WIDTH, HEIGHT))
        self.clock = pygame.time.Clock()
        self.font = pygame.font.SysFont("consolas", 20)
        self.big_font = pygame.font.SysFont("consolas", 26, bold=True)

        self.player_id = player_id
        self.channel = channel

        self.redis = redis.Redis(host=redis_host, port=redis_port, decode_responses=False)
        self.redis.ping()

        self.inbox: queue.Queue = queue.Queue()
        self.receiver = RedisReceiver(self.redis, self.channel, self.inbox)
        self.receiver.start()

        self.my_x = random.uniform(80, WIDTH - 80)
        self.my_y = random.uniform(80, HEIGHT - 80)
        self.my_hp = PLAYER_MAX_HP
        self.my_score = 0
        self.my_color = self._random_color()

        self.facing = (1.0, 0.0)
        self.last_shot = 0.0
        self.last_broadcast = 0.0

        self.players: Dict[str, RemotePlayer] = {}
        self.bullets: List[Bullet] = []

        self.player_sprites = self._load_player_sprites(PLAYER_SPRITES)
        self.my_sprite_id = self._select_sprite_id(self.player_id)

    def _load_player_sprites(self, paths: List[str]) -> Dict[str, pygame.Surface]:
        sprites: Dict[str, pygame.Surface] = {}
        for path in paths:
            if not path:
                continue
            sprite_id = os.path.basename(path)
            sprite = self._load_sprite(path, PLAYER_SIZE, PLAYER_SIZE)
            if sprite is not None:
                sprites[sprite_id] = sprite
        return sprites

    def _get_player_sprite(self, sprite_id: Optional[str]) -> Optional[pygame.Surface]:
        if not sprite_id:
            return None
        return self.player_sprites.get(sprite_id)

    def _select_sprite_id(self, player_id: str) -> Optional[str]:
        if not self.player_sprites:
            return None
        sprite_ids = sorted(self.player_sprites.keys())

        # For IDs like player1/player2/player3, assign predictable different sprites.
        match = re.search(r"(\d+)$", player_id)
        if match:
            idx = (int(match.group(1)) - 1) % len(sprite_ids)
            return sprite_ids[idx]

        # Fallback for non-numeric IDs.
        idx = sum(ord(ch) for ch in player_id) % len(sprite_ids)
        return sprite_ids[idx]

    def _load_sprite(self, path: Optional[str], width: int, height: int) -> Optional[pygame.Surface]:
        if not path:
            return None
        try:
            image = pygame.image.load(path).convert_alpha()
            return pygame.transform.smoothscale(image, (width, height))
        except Exception:
            print(f"Warning: could not load sprite '{path}', using default shape.")
            return None

    def _player_rect(self, x: float, y: float) -> pygame.Rect:
        return pygame.Rect(int(x - PLAYER_SIZE / 2), int(y - PLAYER_SIZE / 2), PLAYER_SIZE, PLAYER_SIZE)

    def _bullet_rect(self, x: float, y: float) -> pygame.Rect:
        size = BULLET_RADIUS * 2
        return pygame.Rect(int(x - BULLET_RADIUS), int(y - BULLET_RADIUS), size, size)

    def _hit_player(self, bullet_x: float, bullet_y: float, player_x: float, player_y: float) -> bool:
        return self._bullet_rect(bullet_x, bullet_y).colliderect(self._player_rect(player_x, player_y))

    def _angle_from_facing(self, dx: float, dy: float) -> float:
        return math.degrees(math.atan2(dy, dx)) + SPRITE_BASE_ANGLE_OFFSET

    def _random_color(self) -> Tuple[int, int, int]:
        return (
            random.randint(70, 240),
            random.randint(70, 240),
            random.randint(70, 240),
        )

    def _send(self, packet: dict) -> None:
        packet["id"] = self.player_id
        packet["ts"] = time.time()
        self.redis.publish(self.channel, json.dumps(packet))

    def _handle_network(self) -> None:
        now = time.time()
        while True:
            try:
                packet = self.inbox.get_nowait()
            except queue.Empty:
                break
            ptype = packet.get("type")

            if ptype == "hit":
                target = packet.get("target")
                if target != self.player_id:
                    continue
                self.my_hp = max(0, self.my_hp - 1)
                if self.my_hp == 0:
                    self._respawn()
                continue

            pid = packet.get("id")
            if not isinstance(pid, str):
                continue

            if pid == self.player_id:
                continue

            if ptype == "state":
                color = tuple(packet.get("color", [180, 180, 180]))
                if len(color) != 3:
                    color = (180, 180, 180)

                self.players[pid] = RemotePlayer(
                    x=float(packet.get("x", 0.0)),
                    y=float(packet.get("y", 0.0)),
                    hp=int(packet.get("hp", PLAYER_MAX_HP)),
                    score=int(packet.get("score", 0)),
                    color=(int(color[0]), int(color[1]), int(color[2])),
                    sprite_id=str(packet.get("sprite")) if packet.get("sprite") is not None else None,
                    angle=float(packet.get("angle", 0.0)),
                    last_seen=now,
                )

            elif ptype == "shot":
                dx = float(packet.get("dx", 0.0))
                dy = float(packet.get("dy", 0.0))
                mag = (dx * dx + dy * dy) ** 0.5
                if mag < 0.001:
                    continue
                self.bullets.append(
                    Bullet(
                        owner=pid,
                        x=float(packet.get("x", 0.0)),
                        y=float(packet.get("y", 0.0)),
                        dx=dx / mag,
                        dy=dy / mag,
                    )
                )

        stale = [pid for pid, p in self.players.items() if (now - p.last_seen) > STATE_TIMEOUT]
        for pid in stale:
            del self.players[pid]

    def _respawn(self) -> None:
        self.my_x = random.uniform(80, WIDTH - 80)
        self.my_y = random.uniform(80, HEIGHT - 80)
        self.my_hp = PLAYER_MAX_HP
        self.my_score = max(0, self.my_score - 1)

    def _fire(self) -> None:
        now = time.time()
        if now - self.last_shot < SHOT_COOLDOWN:
            return

        self.last_shot = now
        dx, dy = self.facing
        muzzle_offset = PLAYER_RADIUS + BULLET_RADIUS + 2
        bullet_x = self.my_x + dx * muzzle_offset
        bullet_y = self.my_y + dy * muzzle_offset
        self.bullets.append(Bullet(self.player_id, bullet_x, bullet_y, dx, dy))
        self._send(
            {
                "type": "shot",
                "x": bullet_x,
                "y": bullet_y,
                "dx": dx,
                "dy": dy,
            }
        )

    def _update_movement(self, dt: float) -> None:
        keys = pygame.key.get_pressed()
        vx = 0.0
        vy = 0.0

        if keys[pygame.K_LEFT] or keys[pygame.K_a]:
            vx -= 1.0
        if keys[pygame.K_RIGHT] or keys[pygame.K_d]:
            vx += 1.0
        if keys[pygame.K_UP] or keys[pygame.K_w]:
            vy -= 1.0
        if keys[pygame.K_DOWN] or keys[pygame.K_s]:
            vy += 1.0

        mag = (vx * vx + vy * vy) ** 0.5
        if mag > 0.0:
            vx /= mag
            vy /= mag
            self.facing = (vx, vy)

        self.my_x += vx * PLAYER_SPEED * dt
        self.my_y += vy * PLAYER_SPEED * dt
        self.my_x = max(PLAYER_RADIUS, min(WIDTH - PLAYER_RADIUS, self.my_x))
        self.my_y = max(PLAYER_RADIUS, min(HEIGHT - PLAYER_RADIUS, self.my_y))

    def _update_bullets(self, dt: float) -> None:
        alive: List[Bullet] = []
        for b in self.bullets:
            b.x += b.dx * BULLET_SPEED * dt
            b.y += b.dy * BULLET_SPEED * dt

            if b.x < -20 or b.x > WIDTH + 20 or b.y < -20 or b.y > HEIGHT + 20:
                continue

            if b.owner != self.player_id:
                # Only local client authoritatively detects hits on itself.
                if self._hit_player(b.x, b.y, self.my_x, self.my_y):
                    self._send({"type": "hit", "target": self.player_id, "from": b.owner})
                    continue

            hit_remote = False
            for pid, p in list(self.players.items()):
                if b.owner == pid:
                    continue
                if self._hit_player(b.x, b.y, p.x, p.y):
                    if b.owner == self.player_id:
                        self.my_score += 1
                        self._send({"type": "hit", "target": pid, "from": self.player_id})
                    hit_remote = True
                    break

            if not hit_remote:
                alive.append(b)

        self.bullets = alive

    def _broadcast_state(self) -> None:
        now = time.time()
        if now - self.last_broadcast < NETWORK_TICK:
            return
        self.last_broadcast = now
        self._send(
            {
                "type": "state",
                "x": self.my_x,
                "y": self.my_y,
                "hp": self.my_hp,
                "score": self.my_score,
                "color": [self.my_color[0], self.my_color[1], self.my_color[2]],
                "sprite": self.my_sprite_id,
                "angle": self._angle_from_facing(self.facing[0], self.facing[1]),
            }
        )

    def _draw_grid(self) -> None:
        self.screen.fill(BACKGROUND)
        step = 40
        for x in range(0, WIDTH, step):
            pygame.draw.line(self.screen, GRID, (x, 0), (x, HEIGHT), 1)
        for y in range(0, HEIGHT, step):
            pygame.draw.line(self.screen, GRID, (0, y), (WIDTH, y), 1)

    def _draw_players(self) -> None:
        my_sprite = self._get_player_sprite(self.my_sprite_id)
        if my_sprite:
            my_angle = self._angle_from_facing(self.facing[0], self.facing[1])
            rotated = pygame.transform.rotate(my_sprite, -my_angle)
            rect = rotated.get_rect(center=(int(self.my_x), int(self.my_y)))
            self.screen.blit(rotated, rect)
        else:
            pygame.draw.circle(self.screen, SELF_COLOR, (int(self.my_x), int(self.my_y)), PLAYER_RADIUS)
        me_label = self.font.render(f"{self.player_id} (you)", True, TEXT)
        self.screen.blit(me_label, (int(self.my_x) - 30, int(self.my_y) - 34))

        hp_label = self.font.render(f"HP: {self.my_hp}", True, TEXT)
        self.screen.blit(hp_label, (int(self.my_x) - 16, int(self.my_y) + 18))

        for pid, p in self.players.items():
            remote_sprite = self._get_player_sprite(p.sprite_id)
            if remote_sprite:
                rotated = pygame.transform.rotate(remote_sprite, -p.angle)
                rect = rotated.get_rect(center=(int(p.x), int(p.y)))
                self.screen.blit(rotated, rect)
            else:
                pygame.draw.circle(self.screen, p.color, (int(p.x), int(p.y)), PLAYER_RADIUS)
            tag = self.font.render(pid, True, TEXT)
            self.screen.blit(tag, (int(p.x) - 18, int(p.y) - 34))

            hp = self.font.render(f"HP: {p.hp}", True, TEXT)
            self.screen.blit(hp, (int(p.x) - 16, int(p.y) + 18))

    def _draw_bullets(self) -> None:
        for b in self.bullets:
            pygame.draw.circle(self.screen, BULLET_COLOR, (int(b.x), int(b.y)), BULLET_RADIUS)

    def _draw_hud(self) -> None:
        title = self.big_font.render("Redis Multiplayer Arena", True, TEXT)
        self.screen.blit(title, (14, 10))

        info = self.font.render(
            f"Player: {self.player_id} | Score: {self.my_score} | Connected: {len(self.players)}",
            True,
            TEXT,
        )
        self.screen.blit(info, (16, 42))

        help_line = self.font.render("Move: WASD/Arrows | Shoot: Space | Quit: ESC", True, TEXT)
        self.screen.blit(help_line, (16, HEIGHT - 30))

    def run(self) -> None:
        running = True
        try:
            while running:
                dt = self.clock.tick(FPS) / 1000.0

                for event in pygame.event.get():
                    if event.type == pygame.QUIT:
                        running = False
                    elif event.type == pygame.KEYDOWN:
                        if event.key == pygame.K_ESCAPE:
                            running = False
                        if event.key == pygame.K_SPACE:
                            self._fire()

                self._update_movement(dt)
                self._handle_network()
                self._update_bullets(dt)
                self._broadcast_state()

                self._draw_grid()
                self._draw_players()
                self._draw_bullets()
                self._draw_hud()
                pygame.display.flip()
        finally:
            self.receiver.stop()
            pygame.quit()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Small Redis-backed multiplayer Pygame demo")
    parser.add_argument("--host", default="localhost", help="Redis host")
    parser.add_argument("--port", type=int, default=6379, help="Redis port")
    parser.add_argument("--channel", default="mp_arena", help="Redis Pub/Sub channel")
    parser.add_argument("--player-sprite", default=None, help="Path to player sprite image (PNG recommended)")
    parser.add_argument(
        "--player-sprites",
        nargs="*",
        default=None,
        help="List of player sprite paths; one will be picked randomly for this client",
    )
    parser.add_argument(
        "--player-id",
        default=f"player-{uuid.uuid4().hex[:4]}",
        help="Unique player id for this game client",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    
    try:
        game = Game(
            args.host,
            args.port,
            args.channel,
            args.player_id,
        )
    except redis.exceptions.ConnectionError:
        print("Could not connect to Redis. Start Redis server and retry.")
        return

    game.run()


if __name__ == "__main__":
    main()
