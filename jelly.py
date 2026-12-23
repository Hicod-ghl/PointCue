"""How the slime look moves: a soft mass that runs into its own skin, inside a window that is pulled and thrown."""
from math import exp, hypot

STEP = 1/240


def spring(value, speed, goal, stiff, damp, dt):
    speed += (stiff*(goal-value)-damp*speed)*dt
    return value+speed*dt, speed


class Jelly:
    WALL = .58   # A glance runs from -1 to 1. The mass meets the skin here.
    HEFT = 150.  # Change of window speed, in px/s, that moves the mass at one unit a second.

    def __init__(self):
        self.reset()

    def reset(self):
        self.at, self.speed = [0., 0.], [0., 0.]
        self.skin, self.skin_speed = [0.]*4, [0.]*4          # px outwards: top, right, bottom, left
        self.corners, self.corner_speed = [1., 0., 0., 0.], [0.]*4
        self.stretch, self.stretch_speed = [0., 0.], [0., 0.]
        self.place = self.goal = None                        # window centre while it is pulled or thrown
        self.flow = [0., 0.]                                 # window speed in px/s
        self.held = False
        self.left_over = 0.

    def grab(self, center, goal):
        if self.place is None:
            self.place, self.flow = [center.x(), center.y()], [0., 0.]
        self.goal, self.held = (goal.x(), goal.y()), True

    def release(self):
        """Let go. A slow hand puts the capsule down, a quick one throws it."""
        self.held = False
        fast = hypot(*self.flow)
        if fast < 220:
            return
        self.goal = None
        self.flow = [v*min(1., 2400/fast) for v in self.flow]

    def drop(self):
        self.held = False
        self.place = self.goal = None
        self.flow = [0., 0.]

    def slide(self, bounds, dt):
        """Pull the window behind the hand, or let it glide and bounce off the edge of the screen."""
        for i in (0, 1):
            before = self.flow[i]
            if self.goal is not None:
                goal = min(bounds[i+2], max(bounds[i], self.goal[i]))
                self.place[i], self.flow[i] = spring(self.place[i], before, goal, 430., 29., dt)
            else:
                self.flow[i] *= exp(-7*dt)
                self.place[i] += self.flow[i]*dt
            low, high = bounds[i], bounds[i+2]
            if not low <= self.place[i] <= high:
                self.place[i] = min(high, max(low, self.place[i]))
                self.flow[i] = 0. if self.goal is not None else -.48*self.flow[i]
            # Whatever stops or starts the window, the mass inside carries on for a moment.
            self.speed[i] -= (self.flow[i]-before)/self.HEFT

    def advance(self, dt, aim, weights, bounds):
        """Return whether anything still moves."""
        self.left_over += dt
        while self.left_over >= STEP:
            self.left_over -= STEP
            if self.place is not None:
                self.slide(bounds, STEP)
            for i in (0, 1):
                deep = abs(self.at[i])-self.WALL
                push = -(720*deep+9*self.speed[i]*(1 if self.at[i] > 0 else -1))*(1 if self.at[i] > 0 else -1) if deep > 0 else 0.
                self.speed[i] += push*STEP
                self.at[i], self.speed[i] = spring(self.at[i], self.speed[i], aim[i], 300., 12.5, STEP)
                self.at[i] = max(-1.05, min(1.05, self.at[i]))
                self.stretch[i], self.stretch_speed[i] = spring(self.stretch[i], self.stretch_speed[i], self.flow[i]/4600, 340., 12., STEP)
            hits = [max(0., v*side-self.WALL) for v, side in ((self.at[1], -1), (self.at[0], 1), (self.at[1], 1), (self.at[0], -1))]
            for k in range(4):
                # The side that is hit gives way, the one behind it is drawn in, and the others swell a little.
                goal = 13*hits[k]-6*hits[(k+2) % 4]+2.5*(hits[(k+1) % 4]+hits[(k+3) % 4])
                self.skin[k], self.skin_speed[k] = spring(self.skin[k], self.skin_speed[k], goal, 620., 13., STEP)
                self.skin[k] = max(-2.6, min(4.6, self.skin[k]))
                self.corners[k], self.corner_speed[k] = spring(self.corners[k], self.corner_speed[k], weights[k], 380., 14., STEP)
        travels = False
        if self.place is not None:
            away = 0. if self.goal is None else hypot(*(min(bounds[i+2], max(bounds[i], self.goal[i]))-self.place[i] for i in (0, 1)))
            travels = hypot(*self.flow) >= 6 or away >= .4
            if not travels and not self.held:
                self.drop()
        return travels or any(abs(v) > .05 for v in self.speed+self.corner_speed+self.stretch_speed) or \
            any(abs(v) > .8 for v in self.skin_speed)
