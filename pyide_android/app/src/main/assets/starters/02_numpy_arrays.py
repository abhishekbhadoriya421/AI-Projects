# Lesson 2: NumPy arrays, the foundation of data science in Python
# NumPy does math on whole arrays at once ("vectorised"), which is far faster
# than Python loops. pandas and scikit-learn are built on top of it.

import numpy as np
import matplotlib.pyplot as plt

# --- Creating arrays ---------------------------------------------------------
a = np.array([1, 2, 3, 4, 5])
print("a =", a, "| shape:", a.shape, "| dtype:", a.dtype)

zeros = np.zeros((2, 3))
r = np.arange(0, 10, 2)          # like range(), but an array
lin = np.linspace(0, 1, 5)       # 5 evenly spaced numbers from 0 to 1
print("zeros:\n", zeros)
print("arange:", r)
print("linspace:", lin)

# --- Vectorised math (no loops needed) -------------------------------------
print("\na * 10   =", a * 10)
print("a ** 2   =", a ** 2)
print("a + a    =", a + a)
print("sum, mean, std:", a.sum(), a.mean(), round(a.std(), 3))

# --- 2-D arrays (matrices) ---------------------------------------------------
m = np.array([[1, 2, 3],
              [4, 5, 6]])
print("\nmatrix m:\n", m)
print("shape:", m.shape, "-> 2 rows, 3 columns")
print("column sums:", m.sum(axis=0))
print("row sums:   ", m.sum(axis=1))
print("transpose:\n", m.T)
print("m @ m.T (matrix multiply):\n", m @ m.T)

# --- Indexing, slicing and boolean masks ---------------------------------
data = np.array([12, 45, 7, 88, 23, 61, 5])
print("\ndata[1:4]     =", data[1:4])
print("data > 20     =", data > 20)
print("data[data>20] =", data[data > 20])   # keep only values above 20

# --- Random numbers (used for simulations and ML) ---------------------------
rng = np.random.default_rng(seed=42)      # a seed makes results repeatable
heights = rng.normal(loc=170, scale=8, size=1000)
print(f"\n1000 simulated heights: mean={heights.mean():.1f} cm, std={heights.std():.1f}")

# --- Plot: matplotlib charts show up on the Output tab --------------------
x = np.linspace(0, 2 * np.pi, 200)
fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(9, 3.5))
ax1.plot(x, np.sin(x), label="sin(x)")
ax1.plot(x, np.cos(x), label="cos(x)")
ax1.set_title("Vectorised functions")
ax1.legend()
ax2.hist(heights, bins=30, color="#89b4fa", edgecolor="white")
ax2.set_title("Normal distribution (heights)")
plt.tight_layout()
plt.show()

# --- Your turn ---------------------------------------------------------------
# 1. Create a 3x3 array of numbers 1..9 with np.arange(1, 10).reshape(3, 3).
# 2. Print its diagonal with np.diag(...).
# 3. Plot y = x**2 for x from -5 to 5.
