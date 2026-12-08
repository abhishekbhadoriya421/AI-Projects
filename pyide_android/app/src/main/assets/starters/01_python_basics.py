# Lesson 1: Python basics
# Tap ▶ Run, read the output, then change things and run again.
# Tip: typing shows suggestions above the symbol bar. Tap one to insert it.

# --- Variables and types -------------------------------------------------
name = "Learner"
age = 25
height_m = 1.72
is_learning_ml = True

print("Hello,", name)
print(f"{name} is {age} years old and {height_m} m tall")
print("Types:", type(name), type(age), type(height_m), type(is_learning_ml))

# --- Lists: ordered, changeable -------------------------------------------
scores = [72, 88, 95, 61, 79]
scores.append(90)
print("\nScores:", scores)
print("First:", scores[0], "| Last:", scores[-1], "| Top 3:", sorted(scores, reverse=True)[:3])
print("Average:", sum(scores) / len(scores))

# --- Dictionaries: key -> value -------------------------------------------
student = {"name": "Asha", "course": "ML", "score": 91}
student["passed"] = student["score"] >= 40
for key, value in student.items():
    print(f"  {key:>7}: {value}")

# --- Loops and conditions --------------------------------------------------
print("\nGrades:")
for s in scores:
    if s >= 90:
        grade = "A"
    elif s >= 75:
        grade = "B"
    else:
        grade = "C"
    print(f"  {s} -> {grade}")

# --- List comprehensions (you'll see these everywhere in data science) ----
squares = [n * n for n in range(1, 6)]
evens = [n for n in range(20) if n % 2 == 0]
print("\nSquares:", squares)
print("Evens:", evens)

# --- Functions ---------------------------------------------------------------
def bmi(weight_kg, height_m):
    """Body-mass index = weight / height²."""
    return round(weight_kg / height_m ** 2, 1)

print("\nBMI for 68 kg:", bmi(68, height_m))

# --- Handling errors -------------------------------------------------------
try:
    print(10 / 0)
except ZeroDivisionError as e:
    print("Caught an error:", e)

# --- Your turn ---------------------------------------------------------------
# 1. Write a function is_even(n) that returns True/False.
# 2. Use input(): open the Output tab, expand "Program input",
#    type your name, then uncomment the next two lines and run.
# your_name = input("What's your name? ")
# print("Nice to meet you,", your_name)
