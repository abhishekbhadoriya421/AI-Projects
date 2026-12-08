# Lesson 3: your first machine-learning model
# Goal: predict an iris flower's species from 4 measurements of its petals and
# sepals. The dataset ships inside scikit-learn, so this runs fully offline.
#
# The ML workflow you'll repeat for every project:
#   1. load data -> 2. explore -> 3. split train/test -> 4. train
#   5. evaluate on unseen data -> 6. predict

import pandas as pd
import matplotlib.pyplot as plt
from sklearn.datasets import load_iris
from sklearn.model_selection import train_test_split
from sklearn.neighbors import KNeighborsClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, confusion_matrix

# --- 1. Load data into a pandas DataFrame (a table) -----------------------
iris = load_iris(as_frame=True)
df = iris.frame
df["species"] = df["target"].map(dict(enumerate(iris.target_names)))
print("Rows, columns:", df.shape)
print(df.head())

# --- 2. Explore ----------------------------------------------------------------
print("\nFlowers per species:")
print(df["species"].value_counts())
print("\nAverage measurements per species (cm):")
print(df.groupby("species")[iris.feature_names].mean().round(2))

# --- 3. Split: train on 80%, test on the 20% the model never saw ----------
X = df[iris.feature_names]      # features (inputs)
y = df["target"]                # label (what we want to predict)
X_train, X_test, y_train, y_test = train_test_split(
    X, y, test_size=0.2, random_state=42, stratify=y
)
print(f"\nTraining on {len(X_train)} flowers, testing on {len(X_test)}")

# --- 4 & 5. Train two models and compare ------------------------------------
models = {
    "k-Nearest Neighbours (k=5)": KNeighborsClassifier(n_neighbors=5),
    "Logistic Regression": LogisticRegression(max_iter=500),
}
for name, model in models.items():
    model.fit(X_train, y_train)
    acc = accuracy_score(y_test, model.predict(X_test))
    print(f"{name:28s} accuracy: {acc:.0%}")

best = models["Logistic Regression"]
cm = confusion_matrix(y_test, best.predict(X_test))
print("\nConfusion matrix (rows = true, columns = predicted):")
print(pd.DataFrame(cm, index=iris.target_names, columns=iris.target_names))

# --- 6. Predict a brand-new flower ------------------------------------------
new_flower = pd.DataFrame([[5.9, 3.0, 5.1, 1.8]], columns=iris.feature_names)
pred = best.predict(new_flower)[0]
proba = best.predict_proba(new_flower)[0]
print(f"\nNew flower {new_flower.values[0].tolist()} -> {iris.target_names[pred]}")
for species, p in zip(iris.target_names, proba):
    print(f"  {species:10s} {p:.1%}")

# --- Visualise -----------------------------------------------------------------
fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10, 4))
for target, species in enumerate(iris.target_names):
    part = df[df["target"] == target]
    ax1.scatter(part["petal length (cm)"], part["petal width (cm)"], label=species, alpha=0.7)
ax1.set_xlabel("petal length (cm)")
ax1.set_ylabel("petal width (cm)")
ax1.set_title("Petals separate the species well")
ax1.legend()

ax2.imshow(cm, cmap="Blues")
ax2.set_xticks(range(3))
ax2.set_xticklabels(iris.target_names)
ax2.set_yticks(range(3))
ax2.set_yticklabels(iris.target_names)
for i in range(3):
    for j in range(3):
        ax2.text(j, i, cm[i, j], ha="center", va="center", fontsize=14)
ax2.set_title("Confusion matrix (test set)")
ax2.set_xlabel("predicted")
ax2.set_ylabel("true")
plt.tight_layout()
plt.show()

# --- Your turn ---------------------------------------------------------------
# 1. Try n_neighbors=1 and n_neighbors=15. Does accuracy change?
# 2. Train using only the two petal columns. Is it still accurate?
# 3. Try from sklearn.tree import DecisionTreeClassifier.
