# Simple perceptron implementation in Python
# A perceptron is a basic binary classifier that learns a linear decision boundary.
# It updates weights based on prediction errors using a step activation function.

from typing import List

class Perceptron:
    def __init__(self, num_features: int, learning_rate: float = 0.1):
        self.weights = [0.0] * num_features
        self.bias = 0.0
        self.learning_rate = learning_rate

    def predict(self, inputs: List[float]) -> int:
        total = sum(w * x for w, x in zip(self.weights, inputs)) + self.bias
        return 1 if total >= 0 else 0

    def fit(self, training_inputs: List[List[float]], labels: List[int], epochs: int = 10):
        for _ in range(epochs):
            for inputs, label in zip(training_inputs, labels):
                prediction = self.predict(inputs)
                error = label - prediction
                if error != 0:
                    for i in range(len(self.weights)):
                        self.weights[i] += self.learning_rate * error * inputs[i]
                    self.bias += self.learning_rate * error


if __name__ == "__main__":
    # Example: learn the OR function
    training_data = [
        [0, 0],
        [0, 1],
        [1, 0],
        [1, 1],
    ]
    labels = [0, 1, 1, 1]

    perceptron = Perceptron(num_features=2, learning_rate=0.1)
    perceptron.fit(training_data, labels, epochs=20)

    print("Weights:", perceptron.weights)
    print("Bias:", perceptron.bias)
    for example in training_data:
        print(example, "=>", perceptron.predict(example))
